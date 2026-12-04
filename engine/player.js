/*
 * CapsuleV2Player — a v2 model, playing by itself, for the CAPSULE front end (no UI).
 *
 *   <script src=".../engine/engine.js"></script>
 *   <script src=".../engine/player.js"></script>
 *   const p = await CapsuleV2Player.create(canvas, modelJsonUrl, { reactions: tableOrUrl });
 *   p.react('GREETING');                 // live2d_reaction_maps trigger (+ intensity 1..3)
 *   p.setExpression('삐짐'); p.talk(1500);
 *   p.track({ ParamAngleX: 12, ParamEyeLOpen: 0.8, ... })   // camera values, Live2D IDs or v2 IDs, every frame
 *   p.trackArms({ armLX, armLY, armRX, armRY })              // engine/tracking.js armParams(p.model, rel)
 *   p.lookAt(x, y)                        // -1..1, when there is no camera (mouse, idle wandering)
 *   const stop = p.lipSync(audioEl)       // mouth follows the voice's loudness (<audio> or a Web Audio node); stop()
 *   p.mouth(0.7)                          // or set the mouth yourself every frame (0..1)
 *   p.outfits; p.setOutfit('o1a2b3')       // the tops the model can wear (model.json outfits), cross-faded
 *   p.destroy();
 *
 * Layers each frame, later ones win: tracking / lookAt → breathing → expression (eased 0.3 s; blink multiplies the
 * expression's eye openness) → idle motion (added on top) → the playing motion (faded in / out 0.3 s) → lip sync
 * (opens the mouth at least as far as the voice) → physics.
 * Same rules as viewer/index.html.
 */
(function (root) {
  'use strict';
  const ease = t => t * t * (3 - 2 * t);
  const curveAt = (keys, t) => {
    if (t <= keys[0][0]) return keys[0][1];
    for (let i = 1; i < keys.length; i++) if (t <= keys[i][0]) {
      const [t0, v0] = keys[i - 1], [t1, v1] = keys[i];
      return v0 + (v1 - v0) * (t - t0) / Math.max(1e-6, t1 - t0);
    }
    return keys[keys.length - 1][1];
  };

  function pickReaction(table, trigger, intensity, rnd = Math.random) {
    let cands = (table && table.reactions && table.reactions[trigger]) || [];
    const byInt = cands.filter(c => c.intensity === intensity);
    cands = byInt.length ? byInt : cands.filter(c => c.intensity == null);
    if (!cands.length) return null;
    let r = rnd() * cands.reduce((a, c) => a + (c.weight || 1), 0);
    for (const c of cands) { r -= c.weight || 1; if (r <= 0) return c; }
    return cands[cands.length - 1];
  }

  const TALK_WIDE = -0.55;   // mouth width while talking: the 'o' vowel, as py/motions.py ROUND (the talk motion)

  /** loudness of one audio frame (samples -1..1) → mouth open 0..1: RMS below floor is silence, floor + range is wide open */
  function mouthLevel(samples, floor = 0.02, range = 0.15) {
    let s = 0;
    for (let i = 0; i < samples.length; i++) s += samples[i] * samples[i];
    const rms = Math.sqrt(s / Math.max(1, samples.length));
    return Math.max(0, Math.min(1, (rms - floor) / range));
  }

  class Player {
    constructor(model, opts) {
      this.model = model;
      this.opts = Object.assign({ blink: true, breath: true, idle: true, autoLook: true, headFollow: 0.6 }, opts);
      this.table = null;
      const json = model.json;
      this.defaults = Object.fromEntries(json.params.map(p => [p.id, p.default ?? 0]));
      this.exprIds = new Set((json.expressions || []).flatMap(e => Object.keys(e.params)));
      this.expr = {}; this.exprFrom = {}; this.exprStart = -1;
      // an expression's pose ('add': head / body offsets, Live2D's Add blend): added on top of whatever moves the
      // head this frame (tracking, gaze, idle, motions) and taken off again before the next frame
      this.pose = {}; this.poseFrom = {}; this.poseNow = {};
      this.mouthV = 0; this.mouthAt = -1e9; this.speakW = 0; this.lipNow = {}; this.lip = null;
      this.motion = null; this.queue = [];
      this.idleMo = (json.motions || []).find(x => x.group === 'Idle') || null;
      this.idleW = 0; this.idleLast = {};
      this.tracked = null; this.trackedAt = -1e9; this.arms = null;
      this.look = { x: 0, y: 0 }; this.lookSet = -1e9; this.wander = { x: 0, y: 0, next: 0 };
      this.nextBlink = 0; this.blinkStart = -1;
      this.timers = []; this.t0 = performance.now(); this.last = this.t0;
      this.outfit = (json.outfits || []).length ? 'default' : null; this.fit = null;
      this.running = true;
      this.onReaction = null;
      const tick = now => { if (!this.running) return; this.frame(now); this.raf = requestAnimationFrame(tick); };
      this.raf = requestAnimationFrame(tick);
    }

    has(id) { return id in this.model.params || !!(root.CapsuleV2 && root.CapsuleV2.LIVE2D[id]); }
    get expressions() { return (this.model.json.expressions || []).map(e => e.name); }
    get motions() { return (this.model.json.motions || []).map(m => m.name); }
    get outfits() { return (this.model.json.outfits || []).map(o => ({ name: o.name, label: o.label })); }

    /** wear another top (model.json outfits: 'default' = the picture's own), cross-faded over ms */
    setOutfit(name, ms = 600) {
      const list = this.model.json.outfits || [], o = list.find(x => x.name === name);
      if (!o) return false;
      const P = this.model.params;
      this.fit = { to: o.param, start: performance.now(), ms: Math.max(1, ms),
        from: Object.fromEntries(list.filter(x => x.param in P).map(x => [x.param, P[x.param]])) };
      this.outfit = name;
      return true;
    }

    setExpression(name) {
      // by name, or by the Korean label the capsule backend sends (live2d_expressions.name = '삐짐' …); a user
      // expression (listed after the presets) wins over a preset with the same label
      const list = this.model.json.expressions || [];
      const e = list.find(x => x.name === name) || [...list].reverse().find(x => x.label === name);
      if (!e && name && name !== 'neutral') return false;
      const m = this.model;
      this.exprFrom = Object.fromEntries([...this.exprIds].map(id => [id, id.startsWith('eyeOpen') ? (this.expr[id] ?? 1) : m.params[id]]));
      this.expr = e ? e.params : {};
      this.poseFrom = { ...this.poseNow };
      this.pose = (e && e.add) || {};
      this.exprStart = performance.now();
      return true;
    }

    playMotion(name, { queue = false } = {}) {
      const mo = typeof name === 'object' ? name : (this.model.json.motions || []).find(x => x.name === name);
      if (!mo) return false;
      if (queue && this.motion) { this.queue.push(mo); return true; }
      const m = this.model, prev = this.motion;
      const base = Object.fromEntries(Object.keys(mo.curves).map(id => [id, prev && prev.base && id in prev.base ? prev.base[id] : m.params[id]]));
      this.motion = { mo, start: performance.now(), stopAt: null, base, wrote: {} };
      return true;
    }

    stopMotion() { if (this.motion) this.motion.stopAt = performance.now(); this.queue = []; }

    /** talk for ms: the 'talk' motion (mouth) looped, then faded out */
    talk(ms) {
      const mo = (this.model.json.motions || []).find(x => x.name === 'talk');
      if (!mo || !(ms > 0)) return false;
      const loops = Math.max(1, Math.round(ms / 1000 / mo.duration));
      const curves = {};
      for (const [id, keys] of Object.entries(mo.curves)) {
        curves[id] = [];
        for (let i = 0; i < loops; i++) for (const [t, v] of keys) if (!(i && t === 0)) curves[id].push([t + i * mo.duration, v]);
      }
      return this.playMotion({ name: 'talk*', group: 'Tap', duration: loops * mo.duration, loop: false, curves }, { queue: !!this.motion });
    }

    /** the reaction table: object (engine/reactions.default.json v2) or URL */
    async setReactions(tableOrUrl) {
      const t = typeof tableOrUrl === 'string' ? await (await fetch(tableOrUrl)).json() : tableOrUrl;
      if (!t || !(t.version >= 2)) throw new Error('reaction table version 2+ expected');
      this.table = t;
      return t;
    }

    /** CAPSULE trigger_type (+ intensity 1 눈치 / 2 말 걸기 / 3 서운함) → motion, expression, talk, then back */
    react(trigger, intensity) {
      const c = pickReaction(this.table, trigger, intensity);
      if (!c) return null;
      this.timers.forEach(clearTimeout); this.timers = [];
      if (c.expression) this.setExpression(c.expression);
      const mo = c.motion && (this.model.json.motions || []).find(x => x.name === c.motion);
      if (mo) this.playMotion(mo.name);
      const after = mo ? mo.duration * 1000 : 0;
      if (c.talk) this.timers.push(setTimeout(() => this.talk(c.talk), after));
      this.timers.push(setTimeout(() => this.setExpression(c.then || 'neutral'), Math.max(c.hold || 0, after + (c.talk || 0))));
      if (this.onReaction) this.onReaction(trigger, c);
      return c;
    }

    /** camera values for this frame: { id: value } in Live2D IDs/units (ParamAngleX …) or v2 IDs */
    track(values) { this.tracked = values; this.trackedAt = performance.now(); }
    trackArms(values) { this.arms = values; this.armsAt = performance.now(); }
    lookAt(x, y) { this.look = { x, y }; this.lookSet = performance.now(); }

    /** lip sync, every frame: mouth open 0..1 from the voice's loudness. Opens the mouth at least this far over whatever
     *  the expression / motion has; let go 150 ms after the last call. Head, eyes and blinking keep going (unlike track) */
    mouth(v) { this.mouthV = v; this.mouthAt = performance.now(); }

    /** lip sync from playing audio: an <audio>/<video> element or a Web Audio node (then ctx = its context).
     *  floor / range: the loudness (RMS) that is still silence and how much more opens the mouth fully. Returns stop() */
    lipSync(source, { ctx, floor = 0.02, range = 0.15 } = {}) {
      this.stopLipSync();
      let node = source;
      if (typeof AudioNode === 'undefined' || !(source instanceof AudioNode)) {
        ctx = ctx || this.audioCtx || (this.audioCtx = new AudioContext());
        // an element can be wired to Web Audio only once: keep its node on it, and keep it playing to the speakers
        node = source._capsuleAudio || (source._capsuleAudio = ctx.createMediaElementSource(source));
        node.connect(ctx.destination);
      }
      const an = node.context.createAnalyser(); an.fftSize = 1024;
      node.connect(an);
      const buf = new Float32Array(an.fftSize);
      this.lip = { level: () => { an.getFloatTimeDomainData(buf); return mouthLevel(buf, floor, range); }, an, node, v: 0 };
      return () => this.stopLipSync();
    }

    stopLipSync() {
      if (!this.lip) return;
      try { this.lip.node.disconnect(this.lip.an); } catch (e) { /* already gone */ }
      this.lip = null;
    }

    put(id, v) { if (this.has(id)) this.model.set(id, v); }
    approach(id, goal, k) { if (id in this.model.params) this.model.set(id, this.model.params[id] + (goal - this.model.params[id]) * k); }

    frame(now) {
      const m = this.model, P = m.params, o = this.opts;
      for (const [id, v] of Object.entries(this.poseNow)) if (id in P) m.set(id, P[id] - v);   // last frame's pose off
      for (const [id, v] of Object.entries(this.lipNow)) if (id in P) m.set(id, P[id] - v);     // and last frame's lip sync
      const camOn = now - this.trackedAt < 500;
      // 1. tracking, or looking somewhere by itself
      if (camOn) {
        for (const [id, v] of Object.entries(this.tracked)) this.put(id, v);
      } else {
        let gx = this.look.x, gy = this.look.y;
        if (o.autoLook && now - this.lookSet > 3000) {
          // nobody steers: glance around now and then, mostly ahead
          if (now > this.wander.next) {
            const away = Math.random() < 0.35;
            this.wander = { x: away ? (Math.random() * 2 - 1) * 0.5 : 0, y: away ? (Math.random() * 2 - 1) * 0.2 : 0, next: now + 2000 + Math.random() * 4000 };
          }
          gx = this.wander.x; gy = this.wander.y;
        }
        const hf = o.headFollow;                        // the head turns part of the way, the eyes all the way
        this.approach('angleX', hf * gx, 0.06); this.approach('angleY', hf * gy, 0.06);
        this.approach('eyeX', gx, 0.25); this.approach('eyeY', gy, 0.25);
        this.approach('bodyX', 0.35 * (P.angleX ?? 0), 0.04);
        this.approach('bodyZ', -0.2 * (P.angleX ?? 0), 0.04);
        this.approach('bodyY', 0.25 * (P.angleY ?? 0), 0.04);
      }
      if (this.arms && now - this.armsAt < 500) for (const [id, v] of Object.entries(this.arms)) this.put(id, v);
      else for (const id of ['armLX', 'armLY', 'armRX', 'armRY']) if (!this.motion || !(id in this.motion.mo.curves)) this.approach(id, 0, 0.08);
      // 2. breathing
      if (o.breath && 'breath' in P) m.set('breath', 0.5 - 0.5 * Math.cos((now - this.t0) / 1000 * 2 * Math.PI / 3.6));
      // 3. expression, eased; its eye openness is what the blink closes from
      const et = this.exprStart < 0 ? 1 : Math.min(1, (now - this.exprStart) / 300), ez = ease(et);
      const eyeBase = {};
      for (const id of this.exprIds) {
        if (!(id in P)) continue;
        const goal = this.expr[id] ?? this.defaults[id], from = this.exprFrom[id] ?? goal, v = from + (goal - from) * ez;
        if (id.startsWith('eyeOpen')) { eyeBase[id] = v; continue; }
        if (camOn && id in this.tracked) continue;            // the user's own face wins
        if (!camOn && (id === 'eyeX' || id === 'eyeY')) continue;
        if (et < 1 || id in this.expr) m.set(id, v);
      }
      const camEyes = camOn && ('eyeOpenL' in this.tracked || 'ParamEyeLOpen' in this.tracked);
      if (!camEyes) {
        let open = 1;
        if (o.blink && 'eyeOpenL' in P) {
          if (!this.nextBlink) this.nextBlink = now + 2000;
          if (this.blinkStart < 0 && now > this.nextBlink) this.blinkStart = now;
          if (this.blinkStart >= 0) {
            const u = (now - this.blinkStart) / 320;          // close 35 %, shut 12 %, open 53 %
            open = u < 0.35 ? 1 - ease(u / 0.35) : u < 0.47 ? 0 : u < 1 ? ease((u - 0.47) / 0.53) : 1;
            if (u >= 1) { this.blinkStart = -1; this.nextBlink = now + 2500 + Math.random() * 3000; }
          }
        }
        for (const id of ['eyeOpenL', 'eyeOpenR']) if (id in P) m.set(id, (eyeBase[id] ?? 1) * open);
      }
      // 4. idle motion, added on top (fades out while another motion plays)
      if (this.idleMo) {
        this.idleW += (((o.idle && !this.motion) ? 1 : 0) - this.idleW) * 0.05;
        const t = ((now - this.t0) / 1000) % this.idleMo.duration;
        for (const [id, keys] of Object.entries(this.idleMo.curves)) {
          if (!(id in P)) continue;
          const prev = this.idleLast[id], base = prev && P[id] === prev.v ? prev.base : P[id];
          const v = base + curveAt(keys, t) * this.idleW;
          m.set(id, v); this.idleLast[id] = { v, base };
        }
      }
      // 5. the playing motion
      const mot = this.motion;
      if (mot) {
        const { mo } = mot, el = (now - mot.start) / 1000;
        let t = mo.loop ? el % mo.duration : el, w = Math.min(1, el / 0.3);
        if (!mo.loop && el > mo.duration) w = Math.max(0, 1 - (el - mo.duration) / 0.3);
        if (mot.stopAt) w = Math.min(w, Math.max(0, 1 - (now - mot.stopAt) / 300));
        if (w <= 0 || (this.queue.length && !mo.loop && el > mo.duration)) {
          for (const id of Object.keys(mo.curves)) if (id in P && P[id] === mot.wrote[id]) m.set(id, mot.base[id]);
          this.motion = null;
          if (this.queue.length) this.playMotion(this.queue.shift());
        } else {
          t = Math.min(t, mo.duration);
          for (const [id, keys] of Object.entries(mo.curves)) {
            if (!(id in P)) continue;
            const fresh = mot.wrote[id] !== undefined && P[id] !== mot.wrote[id];
            const b = fresh ? P[id] : mot.base[id];
            const v = b * (1 - w) + curveAt(keys, t) * w;
            m.set(id, v); mot.wrote[id] = v;
          }
        }
      }
      // 5b. the expression's pose, on top (eased in over half a second)
      const pt = this.exprStart < 0 ? 1 : Math.min(1, (now - this.exprStart) / 500), pz = ease(pt);
      const poseNow = {};
      for (const id of new Set([...Object.keys(this.poseFrom), ...Object.keys(this.pose)])) {
        if (!(id in P)) continue;
        const from = this.poseFrom[id] ?? 0, v = from + ((this.pose[id] ?? 0) - from) * pz;
        if (Math.abs(v) > 1e-5) { m.set(id, P[id] + v); poseNow[id] = v; }
      }
      this.poseNow = poseNow;
      // 5c. lip sync: the voice opens the mouth at least this far (opens fast, closes a little slower)
      if (this.lip) {
        const v = this.lip.level();
        this.lip.v += (v - this.lip.v) * (v > this.lip.v ? 0.6 : 0.3);
        this.mouth(this.lip.v);
      }
      const talking = now - this.mouthAt < 150, lipNow = {};
      this.speakW += ((talking ? 1 : 0) - this.speakW) * 0.15;
      if (talking && 'mouthOpen' in P) {
        const add = Math.max(0, Math.min(1, this.mouthV) - P.mouthOpen);
        if (add > 0) { m.set('mouthOpen', P.mouthOpen + add); lipNow.mouthOpen = add; }
      }
      if (this.speakW > 1e-3 && 'mouthWide' in P) {   // a round 'o' mouth while talking, like the talk motion
        const d = (TALK_WIDE - P.mouthWide) * this.speakW;
        m.set('mouthWide', P.mouthWide + d); lipNow.mouthWide = d;
      }
      this.lipNow = lipNow;
      // 6. the outfit cross-fade (the weights of the two outfits sum to 1 all the way)
      if (this.fit) {
        const u = Math.min(1, (now - this.fit.start) / this.fit.ms), e = ease(u);
        for (const [id, from] of Object.entries(this.fit.from)) m.set(id, from + ((id === this.fit.to ? 1 : 0) - from) * e);
        if (u >= 1) this.fit = null;
      }
      // 7. physics, draw
      m.step(Math.min(0.05, (now - this.last) / 1000)); this.last = now;
      if (this.view) m.setView(...this.view);
      m.draw();
    }

    setView(zoom, cx, cy) { this.view = [zoom, cx, cy]; }
    destroy() { this.running = false; cancelAnimationFrame(this.raf); this.timers.forEach(clearTimeout); }
  }

  async function create(canvas, url, opts = {}) {
    if (!root.CapsuleV2) throw new Error('load engine/engine.js first');
    const model = await root.CapsuleV2.load(canvas, url);
    const p = new Player(model, opts);
    const [W, H] = model.json.canvas;
    p.setView(opts.zoom ?? 1, opts.cx ?? W / 2, opts.cy ?? H / 2);
    if (opts.reactions) await p.setReactions(opts.reactions);
    return p;
  }

  root.CapsuleV2Player = { create, Player, pickReaction, curveAt, mouthLevel };
})(typeof window !== 'undefined' ? window : globalThis);
