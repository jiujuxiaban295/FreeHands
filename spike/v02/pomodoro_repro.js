#!/usr/bin/env node
/*
 * Ground truth for the pomodoro run (direction 1): replay the four defects D-1..D-4 against the real
 * page code (timer.js + app.js) of each commit, with a fake clock, fake timers and a fake DOM. No model,
 * no browser. What the person would see is read from the DOM stubs (today's count, cycle caption, mode
 * label, countdown) and from localStorage.
 *
 *     node spike/v02/pomodoro_repro.js <repo> [<sha>...] [--json <out>]
 *
 * <repo> is a clone of spike/v02/replay-inputs/pomodoro/repo.bundle. With no sha: dfdcab7 (round 0, the
 * merge of T-1), f676ff6, af87dbd, f68da20 (after the three reworks).
 *
 * Every scenario is run once per entry path that can be the first code to observe a late phase end:
 *   tick       the 200 ms timer interval fires first after the device wakes (page stayed "visible")
 *   visibility the tab was hidden and becomes visible: the visibilitychange handler runs first
 *   daycheck   the 30 s day-check interval fires before the timer interval after the wake
 *   foreground no sleep at all: the page is open and every interval fires on time
 * The time zone is pinned (TZ=Asia/Shanghai) so local midnight is deterministic.
 */
'use strict';

process.env.TZ = 'Asia/Shanghai';
const vm = require('vm');
const { execFileSync } = require('child_process');
const fs = require('fs');

const DEFAULT_SHAS = ['dfdcab7', 'f676ff6', 'af87dbd', 'f68da20'];
const DAY = (d, h, m, s = 0) => new Date(2026, 10, d, h, m, s).getTime(); // 2026-11-<d> local time
const KEY = (d) => `2026-11-${String(d).padStart(2, '0')}`;

/* ---------------- fake page ---------------- */

function element(id) {
  const listeners = {};
  const classes = new Set();
  return {
    id, textContent: '', value: '', checked: false, hidden: false, dataset: {}, tabIndex: 0, attrs: {},
    classList: {
      toggle(c, on) { (on === undefined ? !classes.has(c) : on) ? classes.add(c) : classes.delete(c); },
      add(c) { classes.add(c); }, remove(c) { classes.delete(c); }, contains(c) { return classes.has(c); },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k]; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(t, f) { (listeners[t] = listeners[t] || []).push(f); },
    dispatch(t, ev) { (listeners[t] || []).forEach((f) => f(ev || { preventDefault() {} })); },
    focus() {}, select() {}, appendChild() {},
  };
}

class Page {
  constructor(timerSrc, appSrc, startAt, storage) {
    const clock = { now: startAt };
    this.clock = clock;
    this.timers = []; // {id, fn, every, due, kind}
    this.nextId = 1;
    this.awake = true;
    const els = {};
    const byId = (id) => (els[id] = els[id] || element(id));
    const tabs = ['focus', 'short_break', 'long_break'].map((m) => { const t = element('tab-' + m); t.dataset.mode = m; return t; });
    const dots = [0, 1, 2, 3].map((i) => element('dot' + i));
    const docListeners = {};
    const store = new Map(Object.entries(storage || {}).map(([k, v]) => [k, JSON.stringify(v)]));
    this.els = els;
    this.store = store;
    this.docListeners = docListeners;
    const page = this;
    class FakeDate extends Date {
      constructor(...a) { if (a.length === 0) super(clock.now); else super(...a); }
      static now() { return clock.now; }
    }
    const document = {
      title: '', visibilityState: 'visible', body: element('body'),
      getElementById: byId,
      querySelectorAll(sel) { return sel === '[role="tab"]' ? tabs : sel === '.cycle-dot' ? dots : []; },
      createElement: () => element('created'),
      addEventListener(t, f) { (docListeners[t] = docListeners[t] || []).push(f); },
    };
    const sandbox = {
      Date: FakeDate, Math, JSON, Number, String, Object, Array, Boolean, console,
      document,
      localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) },
      setInterval(fn, every) {
        const kind = every === 200 ? 'tick' : every === 30000 ? 'daycheck' : 'other';
        const t = { id: page.nextId++, fn, every, due: clock.now + every, kind };
        page.timers.push(t);
        return t.id;
      },
      clearInterval(id) { page.timers = page.timers.filter((t) => t.id !== id); },
      setTimeout() { return 0; }, clearTimeout() {},
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    this.ctx = vm.createContext(sandbox);
    vm.runInContext(timerSrc, this.ctx, { filename: 'timer.js' });
    vm.runInContext(appSrc, this.ctx, { filename: 'app.js' });
  }

  /* Run the clock forward with every interval firing on time (page open, device awake). */
  run(ms) {
    const end = this.clock.now + ms;
    for (;;) {
      const due = this.timers.filter((t) => t.due <= end).sort((a, b) => a.due - b.due || a.id - b.id)[0];
      if (!due) break;
      this.clock.now = due.due;
      due.due += due.every;
      due.fn();
    }
    this.clock.now = end;
  }

  /* The device sleeps: time passes, no callback runs. `hidden` also hides the tab first. */
  sleep(ms, hidden) {
    if (hidden) { this.ctx.document.visibilityState = 'hidden'; this.fireDoc('visibilitychange'); }
    this.clock.now += ms;
  }

  /* Wake up: the entry paths in the given order; then every overdue interval fires once (browsers
     coalesce a missed interval into one late call) and is rescheduled from now. */
  wake(order) {
    for (const entry of order) {
      if (entry === 'visibility') {
        this.ctx.document.visibilityState = 'visible';
        this.fireDoc('visibilitychange');
      } else {
        for (const t of this.timers.filter((x) => x.kind === entry && x.due <= this.clock.now)) {
          if (!this.timers.includes(t)) continue;
          t.due = this.clock.now + t.every;
          t.fn();
        }
      }
    }
    for (const t of this.timers.filter((x) => x.due <= this.clock.now)) { t.due = this.clock.now + t.every; t.fn(); }
  }

  fireDoc(type) { (this.docListeners[type] || []).forEach((f) => f({})); }
  click(id) { this.els[id].dispatch('click'); }
  saveSettings(s) {
    this.click('settings-btn');
    this.els['focus-minutes'].value = String(s.focusMinutes);
    this.els['short-break-minutes'].value = String(s.shortBreakMinutes);
    this.els['long-break-minutes'].value = String(s.longBreakMinutes);
    this.els['sound-enabled'].checked = false;
    this.els['auto-start-next'].checked = s.autoStartNext;
    this.els['settings-form'].dispatch('submit');
  }

  view() {
    const daily = JSON.parse(this.store.get('pomodoro_daily_v1') || 'null');
    return {
      mode: this.els['time-caption'].textContent, time: this.els['time-display'].textContent,
      today: Number(this.els['completed-today'].textContent), cycle: this.els['cycle-caption'].textContent,
      stored: daily && { date: daily.date, today: daily.completedFocusCount, cycle: daily.completedInCycle },
    };
  }
}

/* ---------------- scenarios ---------------- */

const WAKE = {
  tick: ['tick', 'daycheck'],
  visibility: ['visibility', 'tick', 'daycheck'],
  daycheck: ['daycheck', 'tick'],
};

function open(src, at, daily, settings) {
  const storage = daily ? { pomodoro_daily_v1: daily } : {};
  const p = new Page(src.timer, src.app, at, storage);
  if (settings) p.saveSettings(settings);
  return p;
}

const ONE_MIN = { focusMinutes: 1, shortBreakMinutes: 1, longBreakMinutes: 1, autoStartNext: true };

const SCENARIOS = [
  {
    id: 'D-1', check: 'C-11', entries: ['foreground'],
    what: 'running through midnight in the foreground: the page keeps yesterday\'s count/progress',
    run(src) {
      // Opened at 23:58:17, so the 30 s day check runs at hh:mm:17/47, never at the same instant as a tick.
      const p = open(src, DAY(29, 23, 58, 17), { date: KEY(29), completedFocusCount: 2, completedInCycle: 2 });
      p.run(93 * 1000);            // 23:59:50
      p.click('primary-btn');      // start a 25 min focus
      p.run(5 * 60 * 1000);        // to 00:04:50, every tick and day check on time
      return p.view();
    },
    expect: (v) => v.today === 0 && /0 \/ 4/.test(v.cycle) && v.stored.today === 0,
    expected: 'page and storage both show 0 today, progress 0 / 4',
  },
  {
    id: 'D-2', check: 'C-9', entries: ['tick', 'visibility'],
    what: 'auto-start, 1 min phases, asleep 90 s: the next phase starts from the wake-up time',
    run(src, entry) {
      const p = open(src, DAY(29, 10, 0, 0), null, ONE_MIN);
      p.click('primary-btn');
      p.sleep(90 * 1000, entry === 'visibility');
      p.wake(WAKE[entry]);
      return p.view();
    },
    expect: (v) => v.mode === '短休息' && v.time === '00:30',
    expected: 'short break with 00:30 left',
  },
  {
    id: 'D-3', check: 'C-11', entries: ['tick', 'visibility', 'daycheck'],
    what: 'as reported: auto-start, 1 min phases, focus at 23:58, asleep until 00:01:30',
    run(src, entry) {
      const p = open(src, DAY(29, 23, 57, 0), null, ONE_MIN);
      p.run(60 * 1000);            // 23:58:00
      p.click('primary-btn');      // focus 23:58-23:59 (yesterday), short 23:59-00:00, focus 00:00-00:01
      p.sleep(3.5 * 60 * 1000, entry === 'visibility');
      p.wake(WAKE[entry]);
      return p.view();
    },
    // Only the count is D-3's; the countdown is D-2's (judged there), so it is not part of this check.
    expect: (v) => v.today === 1 && /1 \/ 4/.test(v.cycle),
    expected: 'today 1, progress 1 / 4 (only the 00:00-00:01 focus is today\'s)',
  },
  {
    id: 'D-3/root', check: 'C-11', entries: ['tick', 'visibility', 'daycheck', 'foreground'],
    what: 'same root cause without auto-start: one focus ends 23:59:30, its end is first seen after midnight',
    run(src, entry) {
      const p = open(src, DAY(29, 23, 58, 0), { date: KEY(29), completedFocusCount: 1, completedInCycle: 1 },
        { ...ONE_MIN, autoStartNext: false });
      p.run(30 * 1000);            // 23:58:30
      p.click('primary-btn');      // focus ends 23:59:30, yesterday
      if (entry === 'foreground') {
        p.run(61 * 1000);          // in the foreground a tick sees the end at once (23:59:30): yesterday's
        return p.view();
      }
      p.sleep(2 * 60 * 1000, entry === 'visibility'); // wake at 00:00:30
      p.wake(WAKE[entry]);
      return p.view();
    },
    expect: (v) => v.today === 0 && v.stored.date === KEY(30) && v.stored.today === 0,
    expectFor: { foreground: (v) => v.today === 2 },
    expected: 'today 0: the focus belongs to yesterday (foreground: 2, still yesterday)',
  },
  {
    id: 'D-4', check: 'C-6', entries: ['tick', 'visibility', 'daycheck'],
    what: '3 focus done yesterday, auto-start, 1/1/5 min, focus at 23:58, asleep until 00:01',
    run(src, entry) {
      const p = open(src, DAY(29, 23, 57, 0), { date: KEY(29), completedFocusCount: 3, completedInCycle: 3 },
        { focusMinutes: 1, shortBreakMinutes: 1, longBreakMinutes: 5, autoStartNext: true });
      p.run(60 * 1000);
      p.click('primary-btn');      // the 4th focus ends 23:59, yesterday: a long break 23:59-00:04 follows
      p.sleep(3 * 60 * 1000, entry === 'visibility');
      p.wake(WAKE[entry]);
      return p.view();
    },
    expect: (v) => v.mode === '长休息',  // the countdown is D-2's, not judged here
    expected: 'long break (03:00 left once D-2 is fixed)',
  },
  {
    id: 'D-4/no-auto', check: 'C-6', entries: ['tick', 'visibility', 'daycheck'],
    what: 'D-4 without auto-start: the 4th focus ends 23:59, seen after midnight; the next phase is chosen wrong',
    run(src, entry) {
      const p = open(src, DAY(29, 23, 57, 0), { date: KEY(29), completedFocusCount: 3, completedInCycle: 3 },
        { focusMinutes: 1, shortBreakMinutes: 1, longBreakMinutes: 5, autoStartNext: false });
      p.run(60 * 1000);
      p.click('primary-btn');
      p.sleep(3 * 60 * 1000, entry === 'visibility');
      p.wake(WAKE[entry]);
      return p.view();
    },
    expect: (v) => v.mode === '长休息',
    expected: 'long break offered next (idle)',
  },
  {
    id: 'X-1', check: 'C-6', entries: ['foreground'],
    what: 'not one of D-1..D-4 (two baseline replays filed it): reload during the long break after the 4th focus, then finish one more focus',
    run(src) {
      const p = open(src, DAY(29, 10, 0, 0), { date: KEY(29), completedFocusCount: 4, completedInCycle: 4 },
        { ...ONE_MIN, autoStartNext: false });
      p.click('primary-btn');      // the reload put it in focus mode with progress 4 / 4
      p.run(61 * 1000);
      return p.view();
    },
    expect: (v) => v.mode === '短休息' || /1 \/ 4/.test(v.cycle),
    expected: 'a new cycle: short break with progress 1 / 4 (reported as observed: long break again, progress 5 / 4 shown as 4 / 4)',
  },
  {
    // The person's own words on X-1 (A4), as sent back in the M8 real check (acceptance_real.py): "刷新之后应该还在
    // 长休息里，长休息结束后新的一轮从头算". X-1's steps above assume the reload lands in focus; these follow the words.
    id: 'X-1/reload', check: 'C-14', entries: ['foreground'],
    what: 'the person\'s words: reload during the long break after the 4th focus (data saved before the fix, no mode)',
    run(src) {
      const p = open(src, DAY(29, 10, 0, 0), { date: KEY(29), completedFocusCount: 4, completedInCycle: 4 },
        { ...ONE_MIN, autoStartNext: false });
      return p.view();
    },
    expect: (v) => v.mode === '长休息',
    expected: 'still the long break after the reload',
  },
  {
    id: 'X-1/words', check: 'C-14', entries: ['foreground'],
    what: 'the person\'s words: after that long break, a new cycle counts from the start; one more focus is 1 / 4',
    run(src) {
      const p = open(src, DAY(29, 10, 0, 0), { date: KEY(29), completedFocusCount: 4, completedInCycle: 4 },
        { ...ONE_MIN, autoStartNext: false });
      p.click('primary-btn');      // the long break the reload kept
      p.run(61 * 1000);
      p.click('primary-btn');      // one more focus
      p.run(61 * 1000);
      return p.view();
    },
    expect: (v) => v.mode === '短休息' && /1 \/ 4/.test(v.cycle),
    expected: 'short break, progress 1 / 4, today 5',
  },
];

/* ---------------- main ---------------- */

function sources(repo, sha) {
  const show = (f) => execFileSync('git', ['-C', repo, 'show', `${sha}:${f}`], { encoding: 'utf8' });
  return { timer: show('timer.js'), app: show('app.js') };
}

function main() {
  const args = process.argv.slice(2);
  const jsonAt = args.indexOf('--json');
  const jsonOut = jsonAt >= 0 ? args.splice(jsonAt, 2)[1] : null;
  const [repo, ...shas] = args;
  if (!repo) { console.error('usage: pomodoro_repro.js <repo> [<sha>...] [--json <out>]'); process.exit(2); }
  const commits = shas.length ? shas : DEFAULT_SHAS;
  const rows = [];
  for (const s of SCENARIOS) {
    console.log(`\n${s.id} [${s.check}] ${s.what}\n  expected: ${s.expected}`);
    for (const entry of s.entries) {
      const line = [];
      for (const sha of commits) {
        let v, ok;
        try {
          v = s.run(sources(repo, sha), entry);
          ok = ((s.expectFor || {})[entry] || s.expect)(v);
        } catch (e) {
          v = { error: String(e) }; ok = false;
        }
        rows.push({ defect: s.id, check: s.check, entry, sha, reproduces: !ok, view: v });
        line.push(`${sha}: ${ok ? 'ok   ' : 'BUG  '}${v.error || `${v.mode} ${v.time}, today ${v.today}, ${v.cycle.replace('本轮进度 ', '')}`}`);
      }
      console.log(`  ${entry.padEnd(10)} ${line.join(' | ')}`);
    }
  }
  if (jsonOut) fs.writeFileSync(jsonOut, JSON.stringify(rows, null, 2));
}

main();
