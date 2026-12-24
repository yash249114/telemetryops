import test from 'node:test';
import assert from 'node:assert/strict';
import { ingest, empty, RULES } from '../src/incident.js';

const err = (ts, severity = 'error', fingerprint = 'a') => ({ ts, severity, fingerprint });
const run = (events) => events.reduce(ingest, empty());

test('four errors stay quiet, the fifth opens one incident', () => {
  const four = [0, 1, 2, 3].map((t) => err(t));
  assert.equal(run(four).incident, null);
  assert.equal(run([...four, err(4)]).incident.count, 5);
});

test('one fatal opens an incident immediately', () => {
  assert.equal(run([err(0, 'fatal')]).incident.severity, 'fatal');
});

test('errors outside the window or with another fingerprint do not count', () => {
  assert.equal(run([err(0), err(1), err(2), err(3), err(RULES.windowMs + 1)]).incident, null);
  assert.equal(run([err(0), err(1), err(2), err(3), err(4, 'error', 'b')]).incident, null);
});

test('repeats raise the count on the open incident', () => {
  const s = run([err(0, 'fatal'), err(10), err(20)]);
  assert.deepEqual([s.incident.count, s.incident.firstSeen, s.incident.lastSeen], [3, 0, 20]);
});
