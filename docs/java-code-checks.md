# Java 提交检查与 TFS 合并校验

AutoDev 在研发阶段提供 Java 编码规范，并在提交前核对新增 Java 代码的包名与扫描配置。基础检查落实 SonarQube 的小写包名规则（java:S120），登记了 Java 检查配置的仓库还会运行 Checkstyle 和阿里巴巴 P3C。工作区文件与任务的目标分支基线使用同一组规则，新增问题附带工具、规则、文件和行号。

Checkstyle 检查 80 行有效代码的方法上限、循环与判断最多嵌套 3 层、空异常处理、直接调用 `printStackTrace`、直接记录敏感变量和在 JDBC 调用中拼接 SQL 参数等写法。P3C 的规则用于补充 Java 编码规范检查。执行器需要可用的 JDK 和 Maven。扫描依赖下载到执行器数据目录，仓库的 Maven 和扫描配置由项目维护。

## 登记仓库和分支

在项目的 `quality_profile.java_code_checks` 中登记一个配置。`repository` 对应任务工作区的仓库名，`target_branch` 对应目标分支。

```json
{
  "java_code_checks": [
    {
      "repository": "webservice-scczp-sd",
      "target_branch": "dev_sd",
      "mode": "observe"
    }
  ]
}
```

- `observe` 记录预检结果。使用同一 PR 的正式扫描回执对照新增问题与规则编号。
- `enforce` 拦截新增的 Checkstyle 错误、新增扫描跳过设置及 `blocking_p3c_rules` 中列出的 P3C 规则。代码错误交给原有的有限次数修复流程，提交前校验暂存区 Java 文件与已扫快照一致。工具执行失败时暂停提交。
- 对需要独立跑 Maven 单测的仓库，可以配置 `unit_tests`，包括 `classes`（测试类选择器）、`pom`（仓库内相对路径，可选）和 `maven_profile`（可选）。AutoDev 从本次生成的 Surefire XML 确认实际执行了测试。

## 使用正式 TFS 构建作为自动合并条件

管理者用试点 PR 核对规则版本、质量配置、扫描范围及新增问题定义，并确认目标分支上已启用的必需构建。启用 `enforce` 时，可以在 `required_merge_builds` 列出已核实的 TFS 构建定义编号。这一配置适用于经 PR 合并的交付模式。

AutoDev 按 PR 的当前源提交与合并预览核对 TFS 策略，再确认构建定义、PR 合并引用和合并预览提交与成功构建记录一致。每个登记的构建通过后，才允许 AutoDev 开启自动完成。产品人工审核继续由审核人投票，四川自动审核模式使用既有审核账号。

对于已核实的 Sonar 质量门禁代码问题，平台在原 PR 的隔离仓库自动修复。平台先验证改动范围和本地构建，再推送修复提交，等待 TFS 扫描新的合并预览。失败后按退避时间继续，直到修复成功或任务终止。任务详情的审核合并页可查看每轮修复使用的构建、规则、验证结果及提交。

仓库预设将四川省调接口 `webservice-scczp-sd/dev_sd` 登记为观察试点。正式规则和构建定义可从 TFS 核实后再按项目启用阻断。
