# sandbox

> protected_paths 与 allowed_paths 之外的改动不落岸
> kind: gate
> proof: protected path blocks ready_to_commit

## 怎么判

越界改动即 violations 非空，不进 ready；路径本身也做穿越检查。

## 为什么

护住的是「这趟只该动这些」，不是「不许犯错」——越界是要人来看的。
