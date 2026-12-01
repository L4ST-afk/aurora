# report-fact-verdict-split

> result.md 只放事实，评审结论另写 verdict.md，且不回喂评审
> kind: gate
> proof: 报告分栏：verdict.md 独立写入，且列入引擎过程件

## 怎么判

result.md 只列 build/test/goal/attempts/fingerprint 等可独立核的事实。
Reviews、Acceptance votes、Escalation、Violations、Independence 与 gaps 栏写进 verdict.md。
review_bridge 不把 verdict.md 当证据，也不当手稿原文喂回；旧卡里的结论行仍由 `_strip_self_verdict` 剥掉。

## 为什么

事实与结论混在一份时，评审下一轮读到自己的 `- Reviews: FAIL` 就当新证据，
形成循环引用：上一轮说不行 ⇒ 这一轮证据里写着不行 ⇒ 还是不行。结论不是证据。
