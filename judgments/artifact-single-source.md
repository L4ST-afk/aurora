# artifact-single-source

> 缓存与构建产物只认一份判据，三处共用
> kind: gate
> proof: 缓存判据单源：不再出现 TOOL_CACHE_DIRS／_CACHE_DIRS／_is_artifact 三套

## 怎么判

「这条路径是不是跑命令的副产物」只允许 `_is_tool_cache` 一个函数回答。
ignored_paths、worktree_fingerprint、scan_violations 都调它，⛔ 不各写一套目录表。
`__pycache__`、`.pyc`、`node_modules`、`dist/`、`build/`、`.next/`、`target/` 等都不算业务改动；
`src/cache.py`、`src/dist.py` 这类真源码不误伤。

## 为什么

三处各写一套时，一处加了 `dist/` 另一处没加，同一份改动在 commit 眼里「不算改动」、
在越界扫描眼里「越界」、在指纹眼里「树变了」。判据分叉比漏判更难查，因为每一处单看都「有道理」。
