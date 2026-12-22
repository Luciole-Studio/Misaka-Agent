import { setTimeout as delay } from "node:timers/promises";
import type { ManagedService } from "./service-process.js";

type Decision = "background" | "stop" | "cancel";
export async function requestExit(
  service: Pick<ManagedService, "activity" | "stopAll">,
  ask: (active: number) => Promise<Decision>,
  timeoutMs = 15000
): Promise<"background" | "cancel" | "quit" | "unconfirmed"> {
  const count = (n: number) => {
    if (!Number.isSafeInteger(n) || n < 0) throw new Error("activity");
    return n;
  };
  try {
    const active = count(await service.activity());
    if (!active) return "quit";
    const choice = await ask(active);
    if (choice === "background" || choice === "cancel") return choice;
    if (choice !== "stop") return "unconfirmed";
    const deadline = performance.now() + timeoutMs;
    count(await service.stopAll());
    // Re-read from this owner. A stop receipt alone does not prove inactivity.
    let remaining = count(await service.activity());
    while (remaining && performance.now() < deadline) {
      await delay(Math.min(250, deadline - performance.now()));
      remaining = count(await service.activity());
    }
    return remaining ? "unconfirmed" : "quit";
  } catch {
    return "unconfirmed";
  }
}
