// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { staleVersion } from "./version";

describe("staleVersion", () => {
  it("spots a hub that runs another version than the page", () => {
    expect(staleVersion("0.33.0", "0.32.1")).toBe(true);
  });
  it("is quiet when they match, with or without a leading v", () => {
    expect(staleVersion("0.32.1", "0.32.1")).toBe(false);
    expect(staleVersion("v0.32.1", "0.32.1")).toBe(false);
  });
  it("is quiet when either version is unknown", () => {
    expect(staleVersion(undefined, "0.32.1")).toBe(false);
    expect(staleVersion("0.32.1", "")).toBe(false);
  });
});
