// Spike for direction 5: replay the pomodoro defect classes on the code built from the referenced
// plan (research_plan.py -> exec_probe.py). No model: a fake clock and an in-memory storage drive the
// pure core module `js/core.js` of one commit.
//
//     node spike/v02/pomodoro_refs_repro.js <path to a core.js>
//
// Each scenario prints ok / WRONG. Only the core is exercised: app.js wiring (visibilitychange, the
// heartbeat, redraws) is not, so the idle-page midnight redraw (D-1 of 11-30, D-2 of this run) is not
// covered. Old D-4 (the cycle reset before the 4th focus is settled) cannot happen in this design: the
// day rollover does not touch the cycle count.
'use strict';

const path = require('path');
const core = require(path.resolve(process.argv[2]));

const MIN = 60 * 1000;

function memoryStorage() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)),
           removeItem: (k) => m.delete(k), _m: m };
}

function timer(settings, now, storage) {
  return new core.PomodoroTimer({ nowFn: () => now.t, storage: storage || memoryStorage(), settings });
}

// Run the current phase to its natural end, observed right on time.
function finish(tm, now) {
  tm.start(now.t);
  now.t += tm.snapshot().remainingMs + 1;
  tm.tick(now.t);
}

const results = [];
function check(name, ok, got) {
  results.push({ name, ok, got });
  console.log(`${ok ? 'ok   ' : 'WRONG'} ${name}${ok ? '' : `  (got ${JSON.stringify(got)})`}`);
}

// 1. 11-30 D-2 / this run's D-4: an overdue focus, auto-start break. The break counts from when the focus
//    really ended, not from when the page next ran code.
{
  const now = { t: new Date(2026, 10, 30, 10, 0).getTime() };
  const tm = timer({ focusMinutes: 1, shortBreakMinutes: 5, autoStartBreak: true }, now);
  tm.start(now.t);
  now.t += 3 * MIN;
  const s = tm.tick(now.t);
  check('overdue focus, auto break: break has 3:00 left', s.mode === 'shortBreak' && Math.round(s.remainingMs / 1000) === 180,
        { mode: s.mode, left: Math.round(s.remainingMs / 1000) });
}

// 2. 11-30 D-3 / this run's D-6: a focus that ended before midnight, seen only after midnight, is not
//    counted as today's.
{
  const now = { t: new Date(2026, 10, 30, 23, 30).getTime() };
  const tm = timer({}, now);
  tm.start(now.t);
  now.t = new Date(2026, 11, 1, 8, 0).getTime();
  const s = tm.tick(now.t);
  check("focus ended 23:55, seen 08:00 next day: today's count is 0", s.completedFocusToday === 0,
        { completedFocusToday: s.completedFocusToday });
}

// 3. this run's D-7: both auto-starts, away 6.5 minutes: one tick catches up to the real phase.
{
  const now = { t: new Date(2026, 10, 30, 10, 0).getTime() };
  const tm = timer({ focusMinutes: 1, shortBreakMinutes: 5, autoStartBreak: true, autoStartFocus: true }, now);
  tm.start(now.t);
  now.t += 6.5 * MIN;
  const s = tm.tick(now.t);
  check('away 6.5 min with both auto-starts: focus with 0:30 left', s.mode === 'focus' && Math.round(s.remainingMs / 1000) === 30,
        { mode: s.mode, left: Math.round(s.remainingMs / 1000) });
}

// 4. this run's D-3: pausing an overdue focus before any tick settles it instead of losing it.
{
  const now = { t: new Date(2026, 10, 30, 10, 0).getTime() };
  const tm = timer({ focusMinutes: 1 }, now);
  tm.start(now.t);
  now.t += 2 * MIN;
  const s = tm.pause(now.t);
  check('pause an overdue focus before a tick: counted', s.completedFocusToday === 1,
        { completedFocusToday: s.completedFocusToday, mode: s.mode });
}

// 5. this run's D-5: skipping an unfinished 4th focus does not take the long break or clear the cycle.
{
  const now = { t: new Date(2026, 10, 30, 10, 0).getTime() };
  const tm = timer({ focusMinutes: 1, shortBreakMinutes: 1 }, now);
  for (let i = 0; i < 3; i++) { finish(tm, now); finish(tm, now); }  // focus, short break
  const skipped = tm.skip(now.t);
  if (skipped.mode !== 'focus') finish(tm, now);  // the break the skip led to
  finish(tm, now);
  const s = tm.snapshot();
  check('3 done, skip the 4th, finish the next: long break', s.mode === 'longBreak',
        { afterSkip: skipped.mode, mode: s.mode, cycle: s.cycleFocusCount });
}

// 6. 11-30 A4 (still in the 11-30 delivery): reload during the long break; the next focus starts a new
//    cycle (short break), not a fifth focus of the old one.
{
  const now = { t: new Date(2026, 10, 30, 10, 0).getTime() };
  const storage = memoryStorage();
  const tm = timer({ focusMinutes: 1, shortBreakMinutes: 1, longBreakMinutes: 1 }, now, storage);
  for (let i = 0; i < 3; i++) { finish(tm, now); finish(tm, now); }
  finish(tm, now);  // 4th focus -> long break
  const before = tm.snapshot();
  tm.start(now.t);  // the long break is running
  now.t += 10 * 1000;
  const reloaded = timer({ focusMinutes: 1, shortBreakMinutes: 1, longBreakMinutes: 1 }, now, storage);
  let s = reloaded.snapshot();
  const afterReload = { mode: s.mode, cycle: s.cycleFocusCount };
  if (s.mode !== 'focus') finish(reloaded, now);  // finish the long break if it survived the reload
  finish(reloaded, now);
  s = reloaded.snapshot();
  check('reload during the long break, finish the next focus: short break', s.mode === 'shortBreak',
        { beforeReload: before.mode, afterReload, mode: s.mode, cycle: s.cycleFocusCount, today: s.completedFocusToday });
}

process.exitCode = results.every((r) => r.ok) ? 0 : 1;
