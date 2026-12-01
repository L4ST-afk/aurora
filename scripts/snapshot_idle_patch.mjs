import { registerHooks } from "node:module";

const configuredIdleMs = Number(process.env.AURORA_SNAPSHOT_IDLE_KILL_MS || 3600000);
const idleMs = Number.isFinite(configuredIdleMs) && configuredIdleMs > 0
  ? configuredIdleMs
  : 3600000;
const debug = process.env.AURORA_SNAPSHOT_PATCH_DEBUG === "1";

registerHooks({
  load(url, context, nextLoad) {
    const result = nextLoad(url, context);
    if (!url.endsWith(process.env.AURORA_SNAPSHOT_MODULE || "/runtime.mjs")) return result;

    const source = Buffer.from(result.source).toString("utf8");
    const pattern = /WXt=\d+(?:\*1e3)?/;
    if (!pattern.test(source)) {
      if (debug) console.error("[aurora] 缓冲执行器空闲看门狗：未找到模式");
      return result;
    }

    const patched = source.replace(pattern, `WXt=${idleMs}`);
    if (debug) console.error(`[aurora] 缓冲执行器空闲看门狗改为 ${idleMs}ms`);
    return { ...result, source: patched };
  },
});
