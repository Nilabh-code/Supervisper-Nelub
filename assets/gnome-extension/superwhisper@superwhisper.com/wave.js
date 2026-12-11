// The recording pill's drawing and animation, ported line for line from the
// indicator's Wave (app/indicator/src/pill.rs). Keep the two in step. No Shell
// imports, so app/tests/gnome_extension.py can run it under plain gjs.
import Cairo from 'cairo';

export const ACTIVE_SIZE = [60, 32];
export const READY_SIZE = [45, 8];

const ready = () => [2, 2, 2, 2, 2, 2];

export class Wave {
    constructor() {
        this.mode = 'ready';
        this.latest = ready();
        // The daemon's relative loudness and bass, when it sends them.
        this.voice = null;
        // Recent change in loudness, 0 and up.
        this.motion = 0;
        this.previousLoudness = 0;
        this.start = ready();
        this.values = ready();
        this.levels = [0, 0, 0, 0, 0, 0];
        this.energy = 0;
        this.sine = 0;
        this.counterSine = 0;
        this.changed = null;
        this.lastFrame = null;
        this.active = false;
        this.entered = null;
        this.expand = 0;
        this.barsEnter = 0;
        // Fill, outline and bars; the indicator resolves them from the theme.
        this.bg = [0.12, 0.12, 0.12];
        this.border = [0.95, 0.95, 0.95];
        this.accent = [0.986, 0.986, 0.986];
    }

    theme(bg, border, accent) {
        this.bg = bg;
        this.border = border;
        this.accent = accent;
    }

    /**
     * Applies the indicator's state: {visible, mode, waveform, level, bass}.
     * Returns whether the wave is now active.
     */
    update(state) {
        // Hidden, the pill fades out showing whatever was last drawn, so a
        // hidden state changes nothing that is drawn; the next shown state
        // starts the entry afresh.
        if (!state.visible) {
            this.active = false;
            return false;
        }
        const mode = state.mode;
        if (Array.isArray(state.waveform) && state.waveform.length === 6)
            this.latest = state.waveform.map(v => (Number.isFinite(v) ? Math.min(Math.max(v, 2), 18) : 2));
        this.voice = state.level >= 0 && state.bass >= 0 ? [state.level, state.bass] : null;
        if (mode !== this.mode) {
            // Start transitions from the displayed bars, retaining wave phase.
            this.start = this.values.slice();
            this.mode = mode;
            this.changed = null;
        }
        const active = mode !== 'ready';
        if (active && !this.active) {
            this.entered = null;
            this.expand = 0;
            this.barsEnter = 0;
            this.lastFrame = null;
            this.values = ready();
            this.levels = [0, 0, 0, 0, 0, 0];
            this.energy = 0;
            this.start = ready();
            this.changed = null;
            this.sine = 0;
            this.counterSine = 0;
            this.motion = 0;
            this.previousLoudness = 0;
        }
        this.active = active;
        return active;
    }

    /** One frame at `now` seconds of monotonic time. */
    animate(now) {
        if (this.entered === null)
            this.entered = now;
        if (this.changed === null)
            this.changed = now;
        const enter = 1 - (1 - clamp((now - this.entered) / 0.08, 0, 1)) ** 3;
        this.expand = enter;
        this.barsEnter = enter;
        const dt = this.lastFrame === null ? 1 / 60 : clamp(now - this.lastFrame, 0, 0.05);
        this.lastFrame = now;
        // Changes in the voice speed the crests along, so quiet speech still
        // moves the wave; steady sound settles back to the base speed.
        this.motion *= Math.exp(-dt / 0.25);
        const speed = 1 + 0.6 * Math.min(this.motion, 1);
        this.sine = (this.sine + dt * 2 * Math.PI * 0.8 * speed) % (2 * Math.PI);
        this.counterSine = (this.counterSine + dt * 2 * Math.PI * 1.13 * speed) % (2 * Math.PI);
        if (this.mode === 'recording') {
            const raw = this.latest.map(v => (v - 2) / 16);
            const loudness = this.voice
                ? 0.6 * (0.5 * this.voice[0] + 0.5 * this.voice[1])
                : raw.reduce((a, b) => a + b, 0) / raw.length;
            this.motion += Math.abs(loudness - this.previousLoudness);
            this.previousLoudness = loudness;
            const tau = loudness > this.energy ? 0.03 : 0.12;
            this.energy += (loudness - this.energy) * (1 - Math.exp(-dt / tau));
            for (let i = 0; i < 6; i++) {
                const t = raw[i] > this.levels[i] ? 0.075 : 0.14;
                this.levels[i] += (raw[i] - this.levels[i]) * (1 - Math.exp(-dt / t));
            }
            for (let i = 0; i < 6; i++) {
                const amplitude = 14 * Math.tanh(1.3 * (0.75 * this.energy + 0.25 * this.levels[i]));
                const mix = 0.70 + 0.20 * Math.sin(this.sine + 1.25 * i) +
                    0.10 * Math.sin(this.counterSine - 0.85 * i);
                this.values[i] = 2 + amplitude * mix;
            }
        } else {
            // A continuous wave every frame, blended from the last recording
            // frame over 220 ms.
            const amplitude = this.mode === 'loading' ? 6 : 12;
            const progress = clamp((now - this.changed) / 0.22, 0, 1);
            const ease = progress * progress * (3 - 2 * progress);
            for (let i = 0; i < 6; i++) {
                const target = 2 + amplitude * (0.70 + 0.20 * Math.sin(this.sine + 1.25 * i) +
                    0.10 * Math.sin(this.counterSine - 0.85 * i));
                this.values[i] = this.start[i] + (target - this.start[i]) * ease;
            }
        }
    }

    draw(cr, width, height) {
        const active = this.mode !== 'ready';
        // Animate inside a fixed allocation: centring never changes mid-expansion.
        const w = active ? Math.min(44 + 15 * this.expand, width - 1) : width - 1;
        const h = active ? Math.min(7 + 24 * this.expand, height - 1) : height - 1;
        const x = (width - w) / 2, y = (height - h) / 2;
        cr.save();
        pill(cr, x, y, w, h);
        cr.setSourceRGBA(...this.bg, 0.96);
        cr.fillPreserve();
        cr.setSourceRGBA(...this.border, 0.45);
        cr.setLineWidth(1);
        cr.stroke();
        if (!active) {
            cr.restore();
            return;
        }
        // Clip bars to an inset capsule throughout the entry animation.
        pill(cr, x + 2, y + 2, Math.max(w - 4, 1), Math.max(h - 4, 1));
        cr.clip();
        cr.setSourceRGBA(...this.accent, this.barsEnter);
        const center = y + h / 2;
        // An outer bar at each end; taper around the unchanged 2 px baseline.
        const v = this.values;
        const bars = [v[0], v[0], v[1], v[2], v[3], v[4], v[5], v[5]];
        const taper = [0.30, 0.55, 0.80, 1, 1, 0.80, 0.55, 0.30];
        cr.setLineWidth(2);
        cr.setLineCap(Cairo.LineCap.ROUND);
        for (let i = 0; i < bars.length; i++) {
            const barH = Math.max(Math.min((2 + (bars[i] - 2) * taper[i]) * this.barsEnter, h - 6), 1);
            const barX = width / 2 - 14 + i * 4;
            cr.moveTo(barX, center - Math.max(barH / 2 - 1, 0));
            cr.lineTo(barX, center + Math.max(barH / 2 - 1, 0.01));
            cr.stroke();
        }
        cr.restore();
    }
}

function clamp(value, low, high) {
    return Math.min(Math.max(value, low), high);
}

function pill(cr, x, y, w, h) {
    const radius = h / 2;
    cr.newSubPath();
    cr.arc(x + w - radius, y + radius, radius, -Math.PI / 2, Math.PI / 2);
    cr.arc(x + radius, y + radius, radius, Math.PI / 2, 3 * Math.PI / 2);
    cr.closePath();
}
