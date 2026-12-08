# 折响厅

离线音乐厅扩声教学台架。使用 Python 3.11+ 标准库与 SQLite，在仓库根目录直接运行。场景、功率和时延均为合成教学参数。

## 从空库运行

```sh
work=$(mktemp -d)
python3 -B -m foldhall init --db "$work/hall.sqlite"
python3 -B -m foldhall demo --db "$work/hall.sqlite"
python3 -B -m foldhall report --db "$work/hall.sqlite" --scene beta --revision 4
python3 -B -m foldhall audit --db "$work/hall.sqlite" --scene beta
python3 -B -m unittest discover -s tests -v
```

`init` 可重复执行。`demo` 在同一数据库重复执行会重用原始回执。`report` 默认读取最新修订，`--revision 0` 查看创建时的输入和期初状态。`audit` 只读打开原库，在独立的内存 SQLite 库重放，首次发现差异时返回表和差异证据。

独立操作四种模式时，先取对应夹具中的一条创建事件，再取推进事件。以下命令将事件写入临时目录并从 CLI 提交，可与上述流程共用数据库。

```sh
for pair in geometry:geometry drive:drive field:field run:alpha; do
    command=${pair%%:*}
    fixture=${pair#*:}
    for index in 0 1; do
        python3 -B -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))[int(sys.argv[2])]))' \
            "fixtures/$fixture.json" "$index" > "$work/event.json"
        python3 -B -m foldhall "$command" --db "$work/hall.sqlite" --input "$work/event.json"
    done
done
```

## 单事件输入

创建事件使用 `action: "create"`、`scene`、`event`、`mode`、`version: 1`、`N`、`expected_revision: 0` 和 `input`。`mode` 与命令同名，`N` 在 1–256。推进事件使用 `action: "tick"`、`scene`、`event`、`expected_revision`、`tick` 和 `input`。拍号从 0 开始。场景、事件和候选 ID 允许 1–64 个 ASCII 字母、数字、下划线和连字符。

| 命令 | 创建的 `input` | 推进的 `input` |
|---|---|---|
| `geometry` | `x`、`h`、`j` | `f`、`panel` |
| `drive` | `profile` | `health`、`reset`、`profile_action`（KEEP 或 SET） |
| `field` | `capacity`、`limits`、`W`、`k` | `f`、`occupancy`、`mic`、`emitted`、`paths` |
| `run` | 三个台架的创建字段，可选 `seating` 个人配座名册 | 几何与驱动推进字段加 `occupancy`、`mic`，档案动作还支持 RETUNE；配座报拍以 `seating` 块取代 `occupancy`，档案动作限 KEEP/SET |

- `x` 按 `A`、`B`、`Z1`、`Z2`、`M` 分键，值为 0–20 教学米。板距 `h` 为 1–4 米，`j` 为 1 或 2。帘档 `f` 为 0–2，`panel` 为布尔值。
- 档 `profile` 按源、再按 `low`、`high` 分键，叶为 `{"r":1,"d":0}`，请求 `r` 为 0–3 AU，延时 `d` 为 0–8 ms。`emitted` 同构，叶用 `a` 替代 `r`，取 0–2 AU。`health` 按源给 `KEEP`、`FAIL` 或 `REPAIR`，`reset` 按源给布尔值。
- `profile_action` 对象含 `kind`。`KEEP` 无附加字段，`SET` 附 `profile`，`RETUNE` 附 `candidates`，其键是 1–16 个不同候选的 ID，值是完整档。
- `capacity` 与 `occupancy` 按座区分键，容量 0–20 人，实际占座受各区容量约束。`limits` 按座区、再按带分键，叶为 `min`、`max`，范围 0–100 AU²、闭区间。`W` 为 1–64 ms。`k` 按带分键，范围 0–2。`mic` 为布尔值。
- `paths` 含 `origin: "SYNTHETIC"` 和 `pairs`。`pairs` 按源、再按接收点分键，每对含 `direct` 和 `reflection`，两者均有 `length`、`status`。直达 `OPEN` 且程长 0–20 米，反射比直达多 2、4、6 或 8 米，状态为 `OPEN`、`PANEL_OFF` 或 `OCCLUDED`。每个种类的振幅系数固定为 1 或 1/2。
- 门限与增益接受整数或 `分子/正分母` 字符串，分子绝对值与分母最大均为 1000。输出分数化简为整数或最简分数字符串。输入拒绝浮点、重复键、额外字段、缺失字段，以及用于代替整数的布尔值。

## 每拍与历史证据

1. 固定帘板、座位和声路。每格 1 m²，按格号展开，直达程长 `|x源−x点|`，反射再加 `2h`。关板优先记录 `PANEL_OFF`，开板被盖才记 `OCCLUDED`。历史 `curtain` 含此前覆盖格与板位，`route` 保留所有候选路径。
2. 处理故障、修复和复位。热复位依次检查未锁 `NOT_LOCKED`、仍故障 `FAULT_PRESENT`、热储大于 2 HU `TOO_HOT`。档案先决定再执行。整定冻结拍首状态，排除覆盖、尾音、环路失败及禁用源非零请求、削波、新热锁，按预测总功率和 ASCII ID 排序。`candidate` 含各档试算判据；`NO_FEASIBLE_PROFILE` 继续使用旧档。
3. 健康且未锁时实发 `min(r,2)`，功率 `P=Σa²`，削波热 `J=Σ(r²−a²)·1 ms`。禁用的 `P=J=0`。热账 `Q'=Q−min(Q,4)+P·1 ms+J`，热单位 HU 等于 AU²·ms。`Q'>8` 的新热锁拍末生效，当前实发仍保留。`amplifier`、`emission` 和 `profile` 分别保存热账、逐带实发和档位。
4. 教学声速 1 m/ms。到达 `t=d+声程`，座区仅取 `t<W`，等号记录 `LATE`。低带 250 Hz 与高带 500 Hz 分别用 `t mod 4` 与 `2t mod 4` 取 `(1,0),(0,−1),(−1,0),(0,1)`，先叠加同带向量，再平方取能量。`arrival` 保存逐路径贡献。各拍独立计算。
5. `A=(帘面积的平方米数+占座人数)/2`。`tail` 保存 `T0=1`、`T1=1/(1+A)`、`T2=T1/(1+A)`，通过条件为 `T2≤1/4`。`loop` 使用话筒全部开放路径计算 `L²=k²·|V_M|²`，两带均小于 1 才稳定。`gate` 输出 `OFF`、`ON` 或 `BLOCKED`。`release` 要求座区四带判定、尾音及环路全部通过才为 `READY`，否则为 `DEGRADED` 并列全失败项。

各分录通过场景及修订关联事件及同拍证据。空列表表示该修订没有此类事实，数值 `0` 表示实际记录为零。达到 N 拍后冻结历史。普通业务拒绝（例如热复位拒绝或整定无解）仍提交该拍，输入或并发版本错误不推进。

## 实测夹具

| 夹具 | 运行所得结果 |
|---|---|
| 几何 | A 至 Z1 开板时直达 2 m、反射 4 m。满帘 2 m²，保留反射候选且状态为 `OCCLUDED`。非法帘档返回 `INVALID_INPUT`。 |
| 驱动 | A 正常拍 `(P,J,Q')=(2,0,2)`，削波拍 `(8,10,18)`，随后静音冷却至 14 HU，复位返回 `TOO_HOT`。 |
| 声场 | 满帘两区低高带为 `(1,1)`，`L²=(4/9,4/9)`，话筒 `ON`。空帘且 Z1 占两座时两区为 `(1/4,9/4)`，`L²=(1/9,1)`，话筒 `BLOCKED`。两拍 `T2=1/4`。 |
| 甲 `alpha` | 空帘 A 至两区声程分别为 `(2,4)`、`(4,6)`，两区低高能量均为 `(1/4,9/4)`，`T2=1`，低带和尾音失败。满帘只开放 2、4 ms 的直达，两区均为 `(1,1)`，`T2=1/4`，`READY`。 |
| 乙 `beta` | 两区依次为 `(4,4)`、`(0,4)`、`(4,4)`、四拍 `(0,0)`、`(1,1)`。A 削波拍 `P=8,J=10,Q'=18`，冷却到 14、10、6、2 HU。首次复位 `TOO_HOT`、整定无解；末拍复位成功，`idle` 覆盖失败，`nominal`、`strong` 功率分别为 2、8，选择 `nominal`。A 保持 2 HU，B 保持故障，`READY`。 |
| 丙 `gamma` | 首拍两区 `(1/4,9/4)` 且 `T2=1/4`，`L²=(1/9,1)` 造成 `BLOCKED` 和 `DEGRADED`。次拍两区 `(1,1)`、`T2=1/4`、`L²=(4/9,4/9)`，`ON` 和 `READY`。旧修订推进返回 `REVISION_CONFLICT`。 |

## 个人暴露配座（`run` 可选）

联合 `run` 建场时可在 `input` 中加 `seating` 块，为至多四位实名额编号，并给每人设定最近三拍（本拍及前两个拍号）的低带暴露上限：

```json
"seating": {"people": [{"id": "jia", "limit": 8, "name": "甲"},
                       {"id": "yi", "limit": 8, "name": "乙"}]}
```

`id` 遵守场景 ID 语法且名册内互异；`limit` 接受整数或 `分子/分母` 精确分数（值 0–1000），`name` 为可选显示名。不带 `seating` 的 `run` 场景仍走原路径：推进必填 `occupancy`，档案动作仍可用 KEEP/SET/RETUNE。

配座报拍在推进 `input` 中用 `seating` 块取代 `occupancy`（两者同送按 `INVALID_INPUT` 拒绝）：

```json
"seating": {
  "present": ["jia", "yi"],
  "allowed": {"jia": ["Z1", "Z2"], "yi": ["Z1", "Z2"]},
  "future": [
    {"present": ["jia", "yi"],
     "allowed": {"jia": ["Z1"], "yi": ["Z1", "Z2"]},
     "conditions": {"f": 0, "panel": false, "mic": false,
                    "health": {"A": "KEEP", "B": "KEEP"},
                    "reset": {"A": false, "B": false},
                    "profile_action": {"kind": "KEEP"}}}
  ]
}
```

- `present` 是当拍到场编号（可少于名册；缺席拍剂量计零）。`allowed` 给每位到场者可坐座区，须为非空的 `Z1`/`Z2` 子集。`future` 附接下来最多两拍的排练安排，逐拍给出到场名单、可坐座区和完整工况（`f`、`panel`、`mic`、`health`、`reset`、`profile_action`）；配座拍及其未来工况只接受教员给定的 KEEP/SET，不接受 RETUNE——台架不能靠改档、少排到场者或超用座位接单。
- 台架枚举整段（本拍加后续拍）的全部合法分配：每位到场者恰坐一个允许座区，各区人数不超建场 `capacity`。占座数由选定座次推得，随后按 `drive.py` 的逐拍实发与热账推演（档案相同也可能因故障或热锁实发不同），再按 `field.py` 的座区低带**声场合成后精确能量**计入该拍坐在这里的人；同一座区两路声音抵消也如实归属。每拍按拟定座次形成的占座数核算该拍 `READY`。
- 个人限额按拍号窗口合计本拍与前两个拍号的剂量，**等于上限可以入座**；换区和离席都不清除尚在窗内的旧剂量。只有整段中每个拍号、每个人都满足窗口且分配合法，才确认本拍座次。试排沿各拍功放末态和每人三拍用量连续计算（相同座区人数背后的个人余量可以完全不同）；试排只读不写，确认后只入账本拍真实座次、个人剂量/窗口和该拍台架状态，采用的后续安排作为证据存入版本化 `rehearsal` 分录，未来剂量不进个人账。
- 推荐依据固定、可重复：`MAXIMIN_MARGIN_THEN_DEFER_MOVE`——整段可行的方案中，先最大化段末各人最小窗内余量，再优先保留本拍已入账座次（尽量晚换座），最后按人员与座区 ID 字典序定序。`run` 回执的 `seating` 与 `report` 的 `seating` 视图给出正式座次、每人本拍剂量、窗内剂量与余量、`reserved_for`（段末余量最大的人，即这份座次把余量留给了谁）以及确认当拍采用的整段安排。
- 整段排不下时回滚整笔事务并返回 `SEATING_INFEASIBLE`（退出码 2，`detail.violations` 列出拍号、人员、窗内剂量、上限和超出量）；原座次、个人账、修订号与待报拍号全部保留，被拒事件不登记，可用同一事件号更正工况后重报。已成功的报拍同文重送只取原回执，同 ID 异文返回 `EVENT_CONFLICT`。`report --scene X [--revision R]` 查看正式座次与剂量；`audit` 从原始事件重放并逐表比对 `seating`、`rehearsal` 及全部既有分录。

核对脚本（听众甲 `jia`、乙 `yi`；坐标 A、B、Z1、Z2、M 依次为 0、2、1、0、0；板距板位均 1；空帘关板；早达窗 5 ms；每区一座；两带座区能量范围 0–16；话筒关闭、增益 0；两机健康、不请求复位；低带各发 1、高带不发、初始延时全 0；两人三拍上限均 8）：第 0 拍正式甲 Z1、乙 Z2，剂量 4、0。第 1 拍两人两区自由并附第 2 拍同样自由的安排时，推荐晚挪座：第 1 拍保留原座、第 2 拍互换，段末甲窗内 8（余量 0）、乙 4（余量 4），`reserved_for=["yi"]`；若第 1 拍即预知第 2 拍甲只能坐 Z1，整段规划迫使第 1 拍先互换，否则单看第 1 拍合规而保留原座会使第 2 拍甲累到 12。第 1 拍实际保留原座后，第 2 拍强报甲坐 Z1 按原声场退回（窗内 12）；用同一事件号把 B 的低带延时改成 2 ms（SET）后两区低带能量变为 0、4，甲坐 Z1 的窗内剂量仍为 8。若第 1 拍实际已经互换，第 2 拍用原声场让甲坐回 Z1 即成功，甲恰好累到 8。两条实办路径到第 3 拍都恢复原声场、让甲继续坐 Z1，均能再次通过，甲窗内仍为 8（第 0 拍已退出窗口）。`tests/test_seating.py` 用本地标准库 `unittest` 从报拍、查账、CLI、重放审计、拒绝更正、幂等重送和试排不落账覆盖这些安排。

## 冲突与恢复

退出码 `0` 为办理或查询成功，`2` 为参数、输入或版本类错误，`3` 为数据库忙、存储错误或审计差异。`EVENT_CONFLICT` 表示相同 ID 的规范请求异文，`MODE_CONFLICT` 表示跨台架写入，`TICK_ORDER` 表示拍号不合，`SCENE_COMPLETE` 表示场景结束。`SCENE_EXISTS`、`SCENE_NOT_FOUND` 和 `REVISION_NOT_FOUND` 分别表示重复创建、场景缺失和历史修订缺失。配座整段排不下返回 `SEATING_INFEASIBLE` 且不推进修订，可用原事件号更正后重报。库忙返回 `DB_BUSY`，可以重试原事件。版本冲突时先查最新修订和业务证据，再为下一拍构造新事件。进程中断后用原 ID 和完全相同的请求重试，已提交会返回原回执，未提交会执行一次完整事务；`beta` 演示在最后一次复位整定提交前注入异常并重试。
