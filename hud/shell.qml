// Supervisper HUD — a transparent overlay that listens to `sense stream`.
// MIT licensed. No Superwhisper code is involved; it only reads our JSONL.

import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
    id: root

    property var ribbon: []          // recent pitch samples, oldest first
    property bool dictating: false
    property real pitch: 0
    property real level: -60
    property real syll: 0
    property real arousal: 0
    property string label: "listening"
    property real sinceFrame: 0

    readonly property string senseBin: Quickshell.env("SENSE_BIN") || "sense"
    readonly property string senseArgs: Quickshell.env("SENSE_ARGS") || ""

    readonly property color accent: "#3b9cff"
    readonly property color warm: "#f0a83c"
    readonly property color hot: "#f2555a"
    readonly property color cold: "#5fb8c9"

    function accentFor(a) {
        if (a >= 0.8) return hot;
        if (a >= 0.6) return warm;
        if (a <= 0.25) return cold;
        return accent;
    }

    function push(f) {
        pitch = f.pitch_hz;
        level = f.level_db;
        syll = f.syll_per_min;
        arousal = f.arousal;
        label = f.label;
        var r = ribbon.slice();
        r.push(f.pitch_hz > 0 ? f.pitch_hz : 0);
        if (r.length > 160) r.splice(0, r.length - 160);
        ribbon = r;
        sinceFrame = Date.now();
        paint.requestPaint();
    }

    Process {
        id: sense
        running: true
        command: ["bash", "-lc", "exec \"" + root.senseBin + "\" stream " + root.senseArgs]
        stdout: SplitParser {
            onRead: line => {
                if (!line) return;
                var msg;
                try { msg = JSON.parse(line); } catch (e) { return; }
                if (msg.type === "start") {
                    root.dictating = true;
                    root.ribbon = [];
                } else if (msg.type === "frame") {
                    root.dictating = true;
                    root.push(msg);
                } else if (msg.type === "stop" || msg.type === "state") {
                    root.dictating = false;
                }
            }
        }
        onExited: Qt.callLater(() => sense.running = true)
    }

    Timer {
        interval: 250; running: true; repeat: true
        onTriggered: {
            // Fall back to idle if the stream stalls.
            if (root.dictating && Date.now() - root.sinceFrame > 1500)
                root.dictating = false;
        }
    }

    PanelWindow {
        id: hud
        visible: true
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "supervisper-hud"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

        anchors {
            bottom: true
            left: true
            right: true
        }
        margins.bottom: 52
        implicitHeight: 128

        mask: Region {}

        Rectangle {
            id: card
            width: 620
            height: 104
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            radius: 18
            color: Qt.rgba(0.047, 0.055, 0.075, 0.94)
            border.width: 1
            border.color: Qt.rgba(root.accentFor(root.arousal).r,
                                  root.accentFor(root.arousal).g,
                                  root.accentFor(root.arousal).b, 0.55)
            opacity: root.dictating ? 1 : 0
            visible: opacity > 0.01
            Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }

            // Pitch, left
            Column {
                x: 22
                anchors.verticalCenter: parent.verticalCenter
                spacing: 2
                Row {
                    spacing: 6
                    anchors.horizontalCenter: parent.horizontalCenter
                    Text {
                        text: root.pitch > 0 ? Math.round(root.pitch) : "--"
                        color: "#e8eef8"
                        font.pixelSize: 34
                        font.bold: true
                        font.family: "JetBrainsMono Nerd Font"
                    }
                    Text {
                        text: "Hz"
                        color: "#7c8aa0"
                        font.pixelSize: 12
                        anchors.baseline: parent.bottom
                        anchors.baselineOffset: -6
                    }
                }
                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: root.label
                    color: root.accentFor(root.arousal)
                    font.pixelSize: 11
                    font.letterSpacing: 1.4
                    font.capitalization: Font.AllUppercase
                }
            }

            // Ribbon, middle
            Item {
                id: scope
                x: 132
                width: 320
                height: 104

                Canvas {
                    id: paint
                    anchors.fill: parent
                    anchors.topMargin: 16
                    anchors.bottomMargin: 42
                    renderStrategy: Canvas.Cooperative
                    onPaint: {
                        var ctx = getContext("2d");
                        ctx.reset();
                        var w = width, h = height, n = root.ribbon.length;
                        if (n < 2) return;

                        function yFor(hz) {
                            if (hz <= 0) return h;
                            var lo = Math.log(70), hi = Math.log(400);
                            var v = Math.min(hi, Math.max(lo, Math.log(hz)));
                            return h - (v - lo) / (hi - lo) * h;
                        }

                        var step = w / Math.max(n - 1, 1);
                        var grad = ctx.createLinearGradient(0, 0, w, 0);
                        grad.addColorStop(0, Qt.rgba(0.23, 0.61, 1.0, 0.15));
                        grad.addColorStop(0.7, Qt.rgba(0.23, 0.61, 1.0, 0.85));
                        grad.addColorStop(1, root.accentFor(root.arousal));

                        ctx.beginPath();
                        var started = false;
                        for (var i = 0; i < n; i++) {
                            var hz = root.ribbon[i];
                            if (hz <= 0) { started = false; continue; }
                            var x = i * step, y = yFor(hz);
                            if (!started) { ctx.moveTo(x, y); started = true; }
                            else { ctx.lineTo(x, y); }
                        }
                        ctx.lineWidth = 2.2;
                        ctx.lineJoin = "round";
                        ctx.strokeStyle = grad;
                        ctx.stroke();
                    }
                }

                // Level bar, below the ribbon
                Item {
                    id: levelBar
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: 26
                    height: 4

                    Rectangle {
                        anchors.fill: parent
                        radius: 2
                        color: Qt.rgba(1, 1, 1, 0.08)
                    }
                    Rectangle {
                        width: parent.width * Math.max(0, Math.min(1, (root.level + 60) / 60))
                        height: parent.height
                        radius: 2
                        color: root.accentFor(root.arousal)
                        Behavior on width { NumberAnimation { duration: 90 } }
                    }
                }
            }

            // Pace + arousal, right
            Column {
                x: 486
                width: 112
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8

                Row {
                    spacing: 6
                    Text {
                        text: Math.round(root.syll)
                        color: "#e8eef8"
                        font.pixelSize: 18
                        font.bold: true
                        font.family: "JetBrainsMono Nerd Font"
                    }
                    Text {
                        text: "syl/min"
                        color: "#7c8aa0"
                        font.pixelSize: 10
                        anchors.baseline: parent.bottom
                        anchors.baselineOffset: -3
                    }
                }

                Item {
                    width: 112
                    height: 5
                    Rectangle {
                        anchors.fill: parent
                        radius: 2.5
                        color: Qt.rgba(1, 1, 1, 0.10)
                    }
                    Rectangle {
                        width: parent.width * root.arousal
                        height: parent.height
                        radius: 2.5
                        color: root.accentFor(root.arousal)
                        Behavior on width { NumberAnimation { duration: 120 } }
                    }
                }

                Text {
                    text: "arousal " + root.arousal.toFixed(2)
                    color: "#7c8aa0"
                    font.pixelSize: 10
                    font.family: "JetBrainsMono Nerd Font"
                }
            }
        }
    }
}
