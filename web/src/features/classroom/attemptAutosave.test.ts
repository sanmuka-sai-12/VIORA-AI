import assert from "node:assert/strict";
import test from "node:test";
import { AttemptAutosave, autosaveDelayMs } from "./attemptAutosave.ts";

test("near-expiry edits bypass debounce before the deadline", () => {
  assert.equal(autosaveDelayMs(10_000, 9_500), 0);
  assert.equal(autosaveDelayMs(10_000, 4_500), 500);
  assert.equal(autosaveDelayMs(null, 0), 1200);
});

test("overlapping flushes serialize and drain edits made during a save", async () => {
  const queue = new AttemptAutosave("initial");
  let release: () => void = () => { throw new Error("Save did not start"); };
  const firstSave = new Promise<void>((resolve) => { release = resolve; });
  const sent: string[] = [];
  const send = async (value: string): Promise<void> => {
    sent.push(value);
    if (sent.length === 1) await firstSave;
  };
  queue.update("first");
  const first = queue.flush(send);
  queue.update("latest");
  const second = queue.flush(send);
  assert.deepEqual(sent, ["first"]);
  assert.equal(queue.pending, true);
  release();
  await Promise.all([first, second]);
  assert.deepEqual(sent, ["first", "latest"]);
  assert.equal(queue.pending, false);
});

test("failed save retains the latest edit for an explicit retry", async () => {
  const queue = new AttemptAutosave("initial");
  queue.update("unsaved");
  await assert.rejects(queue.flush(async () => { throw new Error("offline"); }), /offline/);
  assert.equal(queue.pending, true);
  queue.update("newer");
  const sent: string[] = [];
  await queue.flush(async (value) => { sent.push(value); });
  assert.deepEqual(sent, ["newer"]);
  assert.equal(queue.pending, false);
});

test("a clean flush cannot suppress an immediate new edit", async () => {
  const queue = new AttemptAutosave("initial");
  const sent: string[] = [];
  const send = async (value: string): Promise<void> => { sent.push(value); };
  const clean = queue.flush(send);
  queue.update("last-second answer");
  await queue.flush(send);
  await clean;
  assert.deepEqual(sent, ["last-second answer"]);
  assert.equal(queue.pending, false);
});

test("a save acknowledgement cannot clear edits made in flight", async () => {
  const queue = new AttemptAutosave("initial");
  queue.update("first");
  let calls = 0;
  await assert.rejects(queue.flush(async () => {
    calls += 1;
    if (calls === 1) queue.update("second");
    else throw new Error("deadline reached");
  }), /deadline reached/);
  assert.equal(calls, 2);
  assert.equal(queue.pending, true);
});
