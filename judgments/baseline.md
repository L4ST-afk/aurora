# baseline

> 登记过的红不拦回归，未登记的红当场召回
> kind: rule
> proof: apply_baseline 把登记过的红算 KNOWN，未登记的红仍算 UNFIXED

## 怎么判

selftest-baseline.txt 一行「用例名 :: 原因 :: 复查日期」；登记过的红印 KNOWN 且不置 rc=1，未登记的红印 UNFIXED 并置 rc=1；坏行直接 ValueError。

## 为什么

存量假红会把整条回归线变噪音，久了没人看；但把噪音静音，必须连「登记了什么、何时复查」一起亮出来。
