// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { latestOnly } from "./polling";

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("latestOnly", () => {
  it("ignores an older answer that arrives after a newer one", async () => {
    const run = latestOnly();
    const seen: string[] = [];
    const slow = deferred<string>();
    const fast = deferred<string>();
    run(slow.promise, (v) => seen.push(v));
    run(fast.promise, (v) => seen.push(v));
    fast.resolve("new");
    slow.resolve("old");
    await Promise.allSettled([slow.promise, fast.promise]);
    await Promise.resolve();
    expect(seen).toEqual(["new"]);
  });

  it("ignores errors from older requests too", async () => {
    const run = latestOnly();
    const errors: unknown[] = [];
    const old = deferred<string>();
    run(old.promise, () => undefined, (e) => errors.push(e));
    run(Promise.resolve("ok"), () => undefined, (e) => errors.push(e));
    old.reject(new Error("late"));
    await old.promise.catch(() => undefined);
    await Promise.resolve();
    expect(errors).toEqual([]);
  });
});
