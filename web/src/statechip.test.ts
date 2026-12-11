// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from "vitest";
import { shortStatus } from "./components/Tiles";

describe("shortStatus", () => {
  it("drops the health check part, which the state chip shows", () => {
    expect(shortStatus("Up 5 days (healthy)")).toBe("Up 5 days");
    expect(shortStatus("Up 3 hours (unhealthy)")).toBe("Up 3 hours");
    expect(shortStatus("Up 10 seconds (health: starting)")).toBe("Up 10 seconds");
  });

  it("leaves other statuses alone", () => {
    expect(shortStatus("Exited (0) 2 hours ago")).toBe("Exited (0) 2 hours ago");
    expect(shortStatus("Up 2 minutes")).toBe("Up 2 minutes");
  });
});
