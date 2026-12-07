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

## 离线诊断单（故障对热锁）

`diagnose` 办理离线台架的试排诊断单，`diagnosis` 查询进度；两者只写独立的 `diag_ticket`、`diag_reading` 表，不触碰普通联合场景的热账和声场历史。冷却、复位、实发沿用 `foldhall/drive.py`，Z1 低带表读数沿用 `foldhall/field.py` 的早达窗与同带相量叠加。诊断只接受该座区的精确低带能量读数；复位回执、实发分录和教员掌握的真实状态都不会成为学员线索。

开单事件为 `action: "issue"`，输入含 `hall`（`x`、`h`、`j`，规则同几何台架）、`curtain`、`panel`、`W`、`ceiling`（Z1 低带能量上限，整数或分数字符串）、2–8 个 `states`、最多六拍的 `moves`、`beats` 和 `principle`（`EARLY` 或 `QUIET`）。每个状态给 `id`、原始原因 `cause`（不同状态允许同一原因）和两台功放的拍首 `Q`、`fault`、`locked`。每拍最多四个动作，动作含 `id`、完整两带 `profile`（健康动作固定 KEEP，不接受额外 health 字段）和逐源 `reset` 布尔。

签发时规划器对当时仍可能的每个状态沿各自经历逐拍推演：复位在该拍冷却之前判定，拍末新锁只影响下一拍。推荐的每一步都须对所有可能状态满足能量上限，并且无论读到哪个可能值，都仍能在拍限内唯一确认原始原因；两种原因若被某操作并入同一功放状态且读数历史相同，该操作即判不可辨别。没有可兑现走法时返回 `NO_FEASIBLE_POLICY` 且不写库。`EARLY` 优先最快确认，`QUIET` 优先最长的开场静音前缀；同一读数历史在两种原则下都给出同一个下一步，回执的 `confirmation` 标明各原因的确认拍与保住的开场静音拍数。

读数事件为 `action: "reading"`，含事件 `event`、`beat`、约定动作 `move` 和精确 `energy`。拍号不符返回 `BEAT_MISMATCH`，动作与策略不符返回 `MOVE_MISMATCH`，该拍不可能出现的能量返回 `READING_IMPOSSIBLE`，单已确认再交读数返回 `TICKET_COMPLETE`；被拒读数不改变拍号和既有读数。同一事件 ID 重发原文返回原回执，异文返回 `EVENT_CONFLICT`。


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
| `run` | 三个台架的创建字段 | 几何与驱动推进字段加 `occupancy`、`mic`，档案动作还支持 RETUNE |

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

## 冲突与恢复

退出码 `0` 为办理或查询成功，`2` 为参数、输入或版本类错误，`3` 为数据库忙、存储错误或审计差异。`EVENT_CONFLICT` 表示相同 ID 的规范请求异文，`MODE_CONFLICT` 表示跨台架写入，`TICK_ORDER` 表示拍号不合，`SCENE_COMPLETE` 表示场景结束。`SCENE_EXISTS`、`SCENE_NOT_FOUND` 和 `REVISION_NOT_FOUND` 分别表示重复创建、场景缺失和历史修订缺失。库忙返回 `DB_BUSY`，可以重试原事件。版本冲突时先查最新修订和业务证据，再为下一拍构造新事件。进程中断后用原 ID 和完全相同的请求重试，已提交会返回原回执，未提交会执行一次完整事务；`beta` 演示在最后一次复位整定提交前注入异常并重试。
