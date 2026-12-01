# probe-warn

> 够不着的席算警告，⛔ 不算死
> kind: notice
> proof: landing_unverifiable passes with a warning, while a truly dead role still blocks

## 怎么判

落点读不到（跑起来了但没吐模型名）记 landing_unverifiable 并放行；真死（命令不通）才拒。

## 为什么

「没读到」与「读到了坏消息」是两件事，混成一件事就会冤枉可用的席。
