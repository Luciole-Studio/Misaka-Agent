import { parentPort, workerData } from "node:worker_threads";
import { verifyBundle } from "./bundle.js";

parentPort!.postMessage(verifyBundle(workerData));
