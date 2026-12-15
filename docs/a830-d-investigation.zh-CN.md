# D 路线调查：一加 13 的 GPU 排队、内存带宽和 CPU 调度

2026-12-15 · PJZ110 · 23G90 · [性能目标与架构](a830-performance-plan.zh-CN.md) · [离线复算工具](../tools/dispatch_profile.py)

**通知中心要缩短绘制时间，控制中心要让绘制请求更早到。** R109 重复下拉通知中心，抬手后每次送屏对应 21.48 ms 的 GPU 执行区间，110 FPS 的预算只有 9.09 ms。控制中心重复下拉，从按下到面板准备完后的第一笔合成提交，中位数为 72.93 ms；这笔提交到 GPU 开始执行只隔了 0.64 ms。

R109、R110 是带逐笔记录的诊断轮；R114、R115、R117 是正式计时轮。R121 手动试用用于核对启动、固件、调频与慢间隔的关系。R122、R123 的设置启动分析见第 6 节，[构建 #118](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/49524820880) 的单项对照见第 7 节。

## 1. 同样下拉，等待发生在哪里

在两个面板各 24 次下拉中单列首次。对其余 23 次，每次从抬手起看 350 ms，各有 8.05 秒观察时间。每次独立裁剪，表中只合计耗时与次数。

| R109 重复下拉后 | 通知中心 | 控制中心 |
|---|---:|---:|
| 确认送屏 | 374 | 710 |
| 壁纸执行 | 4,884.629 ms | 0 |
| 合成器执行 | 3,148.664 ms | 5,578.560 ms |
| 上一笔已结束，内核还没有记录下一笔提交 | 10.364 ms | 1,932.849 ms |
| 已有提交记录，GPU 空着等下一笔开始 | 6.343 ms | 538.591 ms |
| 提交时还有 3 笔旧任务未结束 | 1,249 / 1,323 | 1 / 2,150 |
| 合成提交后遇到在前面执行的壁纸 | 740 / 747 | 0 / 2,150 |

**通知中心。** 94.4% 的提交在记录时占到当前四笔上限的最后一位。747 笔合成任务中，排在前面的壁纸占用时间中位数为 14.19 ms，含没有等壁纸的 7 笔。几个任务可能在等同一段壁纸绘制，不能累加这些等待。改用实际送屏来源复核：351 个抬手后内部间隔中，344 个有 ≥12 ms 的分段记录，全部匹配到合成任务。其中 214 个在等来源图时遇到前序壁纸执行，合计 1.063 秒，占这 344 个间隔里等待图像就绪时间的 29.4%。共享图是否已写完仍要逐图确认。

这组通知动画里，记录提交后 GPU 空等的时间平均每次送屏只有 `6,343 ÷ 374 ≈ 17 µs`。更换执行顺序可能让个别画面早点出来，但按原来的任务构成，持续达到 110 FPS 需要把每次送屏的串行执行时间缩短约 **57.7%**。优先用 #115 的整段绘制计时与 #116 的后续读写记录，找出代价高的着色器、图像写回和后续读取。不能仅凭下一个使用者是壁纸进程就删帧。

**控制中心。** 按下到进入面板处理 27.223 ms，处理本身 26.012 ms，返回后到下一笔合成提交 17.669 ms，各列取独立中位数。按下到这笔提交直接测得 72.929 ms；15/23 次其间没有 GPU 执行，其余最多 1.043 ms。若只取按下后第一笔合成提交，中位数是 69.220 ms，可能包含准备期间的旧工作。下一步应拆开手势识别、主线程布局、进程间等待和动画提交。第二次确认送屏也要用画面核对是否已响应触摸。

**正式轮交叉检查。** R117 每场去掉可能横跨起手的首份内核汇总，余下各 10 个约五秒的窗口。按提交数对窗口均值加权，通知中心 8,176 笔平均每笔在提交函数中花 3.565 ms，其中队列准入阶段 1.752 ms；控制中心 10,816 笔分别为 1.007 和 0.102 ms。该阶段包括检查和等待空位，发生在提交日志之前。这些是并发调用耗时，不是可直接扣除的帧时间。

## 2. 哪些地方和原厂、平板不同

对照 [OnePlusOSS `.402` 源码][oos] 和完整 OTA 清单校验过的 `vendor_boot`、`dtbo`、`vendor`、`vendor_dlkm`。设备树取 SoC 618、版本 131072、覆盖项 5，GPU 为 Adreno830v2；R121 读到速度分组 232。主机逐字节核对了内核 #95、#101、#113 中的 14 组 GPU 频率、电压等级、总线索引和 12 个内存带宽档位。

| 项目 | OxygenOS `.402` 的驱动 | 一加平板参考 | 一加 13 当前路径 |
|---|---|---|---|
| 工作分派 | [按优先级处理上下文][kgsl-jobs]，普通图形任务映射到 4 级队列；[提交和同步对象分开处理][kgsl-submit] | [只开放直接环形队列][pad-ring]；记录前序其他进程的工作 | [固件调度、单上下文][xnu-queue]，最多 4 笔在途。R121 已确认 `preempt=0` |
| GPU 管理核（GMU） | [500 / 650 MHz][stock-clock]，随总线档位切换；[阈值][kgsl-vote]为 6,074,218 KB/s | [管理核 500 MHz，互连时钟 200 MHz][pad-clock] | R109、R110、R121 启动都选了 [19.2 MHz 晶振][xnu-clock]。实际绘图核心另有调频，最高请求 1,100 MHz |
| 内存峰值请求（IB） | [967 / 1,050 / 1,100 MHz 三档的最小、默认、最大索引都是 11][stock-bin] | 默认主机请求第 11 档，省电模式可回落到显示下限；另有显示供数不足时的临时抬升 | 三档也都请求 11。R121 日志显示主机沿用启动时的请求 |
| 平均带宽请求（AB） | [根据读写量与等待计数调节][kgsl-bus]；GMU 接受时发给固件，否则通过系统互连请求 | [查询能力][pad-query]，支持时在换档时按负载计算。其[初始带宽表][pad-table]也给平均值填了数 | [初始平均值为零][xnu-bw]，运行时只发峰值档位，没有单独请求平均带宽 |

第 11 档单通道表值为 18,597,656 KB/s。原厂按四通道合计 74,390,624 KB/s 归一化平均请求。这是编码基准，现场还缺实际吞吐量、内存等待和显示供数不足的同步读数。原厂还在设备树中给两组 CPU 各配了访存延迟与内存频率表，不能只凭 GPU 的请求反推系统内存速度。

### 固件支持平均带宽查询

本地 GMU 固件与 `.402` 的 `/vendor/firmware/gen80000_gmu.bin` 逐字节一致，88,896 字节。核对了三处：

1. `.402` 的 `msm_kgsl.ko` 首次打开时确实查询属性 122，比较返回值是否等于 1，再检查通道数。[公开源码][kgsl-open]同样先启动调度器，再查询。
2. 静态读取这份固件的命令分派和应答分支。`GET_VALUE`（消息 12）读取属性 122 时，正常应答的数据为 1、错误码为 0。R121 报告接口版本 2.7.1。仍需确认这台手机在运行中收到匹配的应答。
3. [当前 XNU 通用应答处理][xnu-ack]把这类消息的非零数据当失败。直接加一次询问就会误判“支持”。应让查询单独返回数据和状态，并保留其他消息原来的检查。

原厂[启动前建表][kgsl-table]时尚未完成查询，随后才有[运行时平均请求][kgsl-encode]。平板则在建表时就同时填入平均值和峰值，且[运行时同档同总线会提前返回][pad-vote]。把平板整张表搬过来会同时改变多个变量。第一轮只验证查询、活动时间和内存等待；下一轮才在同一峰值档位下单独比较平均请求。

### 管理核时钟能解释多少

R110 连续桌面拖动中，排除时间边界不确定的记录，5,922 笔提交在记录前已无前序任务，记录到执行开始的中位数为 0.624 ms。这个空档包括通知、固件调度和硬件启动，不能全归给管理核。通知中心抬手后几乎全程有旧任务在执行，管理核提速对空档的直接收益更小。

现有[时钟试验路径][xnu-pll]要求显式设置三个启动条件，并保留电源请求。这里的 `touchscreen` 指上游触控配置；本机的 [S3910][dodge-touch] 用 `synaptics` 启动，也会使用同一电源控制器。需要核对共享资源、唤醒、失败恢复和空闲功耗，才能把它列为日用对照。

### 不能直接打开抢占

原厂[设置抢占等级、片上图像保存策略和超时][kgsl-preempt]。当前 [XNU 的可选分支][xnu-preempt]只传开关和零参数。[上游 K90 的试验][k90-preempt]补上等级和超时后仍有 GPU 不再接受任务的记录。当前[缓冲区归还][xnu-memory]还依赖最后一笔完成编号；不同队列间不存在统一的完成先后。优先在提交前识别依赖、缩短昂贵的批次，跨队列要另外验证共享图、回收、读回和故障恢复。

原厂对 2.7.1 的[完成通知][kgsl-active]另取 `active` 统计活动时间。[当前驱动][xnu-retire]只记录开始至结束的跨度。表中的占用率描述串行任务覆盖了多少墙钟时间，里面可能包含访存等待。后续同时记录这两个数，并配对 [GPU 总线的读写和等待计数][kgsl-counters]。

## 3. 同一内存峰值档，哪些任务对 GPU 频率敏感

从每轮通知中心第二次下拉到最后一次收起后 350 ms，含动作间隙。只取提交和结束记录都夹在两份同频率、同累计换档次数报告之间的任务。按进程、缓冲区总数、其中 ≥4 MiB 的数量、命令字数分组。表中是单笔执行中位数和样本数。

| 任务特征 | 967 MHz | 1,050 MHz | 1,100 MHz | 两端耗时差 |
|---|---:|---:|---:|---:|
| R109 壁纸 31 / 11 / 2957 | 8.591 ms（929） | 8.009 ms（249） | 7.696 ms（160） | −10.4% |
| R91 壁纸 31 / 11 / 2957 | 8.561 ms（545） | 8.013 ms（134） | 7.677 ms（495） | −10.3% |
| R109 合成 35 / 13 / 12100 | 4.510 ms（81） | 4.410 ms（17） | 4.371 ms（8） | −3.1% |
| R91 合成 35 / 13 / 12100 | 4.527 ms（15） | 4.432 ms（56） | 4.369 ms（16） | −3.5% |

壁纸这一组值得先做着色器和采样优化。合成这一组优先测内存等待、片上分块和写回。相同的计数特征未必画了相同像素，温度也随时间变化；这里只据此选择回放样本。

## 4. 四核和 2.5 GHz 是怎么来的

- **原厂为 6 颗大核和 2 颗超大核。** `.402` 的 `vendor/etc/perf/targetconfig.xml` 对 SoC 618 标为 `big` 和 `prime`。设备树的三组温度传感器分别为 14、6、8 个，与当前 CPU 两组和 GPU 的读取范围一致。
- **当前启动布局最多列出 7 颗。** R121 加载器留在 0 号核，XNU 从 5 号核启动。[加载器][loader]按距离列出 `5、6、4、7、3、2、1`。[启动参数][boot]取前四颗，两大核加两超大核，四颗都已运行。七核增加的是三颗大核；八核需要重新安排驻留加载器的监看和返回路径。七核尚未在这台手机上验证。
- **限四核早于电量读取。** [桌面配置][desktop]已写入四核和 2,500 MHz，之后[电量配置][battery]把四核纳入已验证组合。上游曾在桌面观察到 3,072 MHz 未改善帧时间；[K90 四核与七核对照][k90-cpu]也没有一致的前台收益。本机尚缺这两项单变量对照。
- **调频分两组，调度按一组。** 调频器按物理编号分组；当前[内核配置][board]最多一个调度簇。[加载器][loader]给部分核标 `small-core`，而 [XNU 12377 的拓扑解析][topology]看 `cluster-type`，缺省按同类核心处理。不能指望增加核心数后系统自动把界面主线程送到超大核。应记录线程等待运行的时间、实际落核与当时频率。

R121 固件报告两组持续档为 3,532.8 / 4,089.6 MHz。按 [2,500 MHz 上限向下取档][cpu-level]，实际请求最高 2,400 / 2,438 MHz，触摸保底也是这两档，持续 550 ms。只抬上限到 3,100 MHz 会允许负载或超时触发 3,072 MHz，触摸保底不会随之提高。

**热机下，超大核的请求频率可能低于大核。** R117 控制中心从第一次按下到最后一次抬手共 54.572 秒，含间隙。超大核在 8.836 秒后降到 1,401 MHz，随后连续 45.735 秒（83.8%）保持该档；大核同期处于 2,400 或 2,227 MHz。第 8 个温度窗口持续 30.042 秒，599 次采样都有效，最高 69.1°C、最低 66.4°C。按[当前保护策略][cpu-heat]，到 70°C 降一档，低于 65°C 才累计回升机会，75°C 或无读数降到最低档。这解释了该窗口为何没有再撞热限、也没恢复高档。R117 记录的是固件接受的请求，缺少各线程的实际运行核和实测频率。

**R121 手动试用时，即使两组 CPU 都请求到配置上限，仍有长停顿。** 先核对两份快照的 86 条变档记录，两个调频域在第 6～13 个完整统计窗口内的变档数逐窗相符。沿用[手动取样口径](a830-performance-plan.zh-CN.md#r121-手动使用暴露的问题)，只取连续至少 3 个慢间隔、每个间隔都有新输入且输入距完成不超过 10 ms 的片段。28 段共 144 个间隔，其中 107 个全程保持 2,400 / 2,438 MHz 请求，仍有 20 个达到 50 ms。这 107 个间隔中，41 个等待新显示请求至少 8 ms，18 个等待图像就绪至少 8 ms，两类重叠 1 个。

再要求相邻两份送屏分段记录都位于同档、同累计变档次数的 GPU 报告之间，能确认其中 60 个间隔还同时请求了 1,100 MHz。仍有 12 个达到 50 ms。最有辨识度的是连续 7 个显示请求：6 个请求间隔依次为 100.078、99.756、99.885、99.943、100.151、100.238 ms。显示驱动收到请求时就已有这个节奏。另一个连续 16 个间隔的片段有 14 次请求提前到达，平均还等了 9.89 ms 才能用图。手动记录没有页面标记，两段都需要按动作复现。

### 旧手势漏掉了约 100 ms 一次的请求

取相邻两条慢间隔记录，要求显示请求编号连续、前一次完成正好是后一个间隔的起点，两个间隔内各有新输入且距完成均不超过 10 ms。比较两次进入显示驱动的时间戳。R121 手动记录有 167 对符合条件，其中 11 对相隔 99～101 ms。另查 R91、R109、R110、R114～R117 的 22 场固定手势，另要求两段都完整落在同一次按住内，3,518 对中没有一对落在这个范围。手动记录没有接触边界，两个比例不能直接比较。

R121 编号 2458～2464 的 7 次请求期间，最新输入时间每次都更新。随后三次请求的最新输入时间保持不变，显示请求仍相隔 99.658、99.923、99.949 ms。前后两份显示汇总的目标均为 120 Hz。下一次要确认这时哪一层应该运动、该层有没有收到动画回调。固定手势难以覆盖的状态栏、图标启动、多任务和资源库要单独复现，不能只跑桌面拖动。

## 5. 固件基线与试验顺序

R91、R109、R110、R114～R117 和 R121 的启动日志都记录了同样长度的两份 GPU 命令微码。当前[助手构建][helper]优先使用指定目录，内核装入时[去掉头四个字节][ucode]。

| 文件 | 历史运行的有效载荷 | `.402` 有效载荷 |
|---|---:|---:|
| `gen80000_sqe.fw` | 111,888 字节 | 111,472 字节 |
| `gen80000_aqe.fw` | 25,336 字节 | 25,040 字节 |

GMU 文件一致；ZAP 文件的可加载段相同，差异落在非加载段。主机已在内存中核对 #97、#116 的离屏及界面助手，分别比较历史输入、仅替换两份命令微码、整套 `.402`。这验证了可分开组装，性能差异和稳定性仍需真机对照。

| 顺序 | 单独验证的变量 | 据什么判断 |
|---|---|---|
| 1 | 历史组合与 `.402` 成套命令微码；先离屏，再同场景 | E0、内存计数、E1 原生尺寸图像、启动与恢复；若有差异，单独核对完整固件组 |
| 2 | 仅观测平均请求能力、实际活动时间、总线读写和等待；同时记录界面线程的等待与落核 | 同一张图的提交前耗时、GPU 执行跨度和等待来源；用轻量组检查记录成本 |
| 3 | 分开测试壁纸绘制、合成写回、平均带宽请求 | 同画质下分别看 GPU 耗时、内存等待、确认送屏和温度。以 Freedreno 为对照 |
| 4 | 四核下单测动态上限，再单测前台调度；最后同频比较四核与七核 | 冷启动、热机、应用切换、资源库及后台并发，保留温控和完整外设 |
| 5 | 单测管理核时钟与提交前排队策略 | 区分空队启动、已排队的旧工作、交互尾延迟和空闲功耗 |

同机原厂 90% 和逐动作 110 FPS 仍按[两套标准](a830-performance-plan.zh-CN.md#1-验收标准)验收。新 AIR 库单独训练 IR3。图形库、内核和固件不同时换组。

## 6. R122 / R123：点开设置和拉下通知中心慢在不同地方

两轮使用内核 #113、图形 #116、显示和手势 #106。R122 训练了 712 个 IR3 条目，进入多任务时手势助手被系统回收。R123 用同版缓存跑完短诊断。以下是旧版本的测量，不能用于给新候选打分。

| 点设置 | 手指按住 | 桌面主线程这轮开始（相对按下） | 这轮持续 | 其中状态栏布局 | 跨松手的送屏间隔 |
|---|---:|---:|---:|---:|---:|
| R122 | 73.667 ms | 85.069 ms | 286.506 ms | 1.154 ms | 413.936 ms |
| R123 | 74.806 ms | 84.521 ms | 326.117 ms | 3.354 ms | 480.185 ms |

R123 的 480.185 ms 中，462.995 ms 在后续 GPU 工作提交前，提交后空档 7.918 ms，GPU 执行 9.272 ms。第一次慢映射也晚于这轮主线程处理。两轮都在按下后 1 ms 内请求了当时允许的最高 CPU 档。旧采样器在松手时停采，所以尚缺主线程实际执行和等待的拆分。新版在诊断模式下跟踪松手后 900 ms，短按另有预算。暂停主线程取栈前先读 Mach 线程时间与状态。`motion_profile.py` 的 `springboard_thread_windows` 只对同一次触摸、同一阶段、同一轮主循环的相邻记录做差；可运行状态也可能在排队。

R123 重复拉下通知中心，三段松手后各 350 ms 内共送屏 52 次。GPU 执行占 1,040,189 µs，壁纸占其中 600,853 µs。两轮的 61 份壁纸分段报告全是 `incomplete`。Freedreno 在相邻标记指向同一命令位置时会写零，旧采样点在 Mesa 处理零值之前。现在仅在写入时已确认同位置、同一条追踪已有时间戳的情况下，使用 Mesa 原生的共用时间戳槽。读回失败仍算缺失。主机复现通过；原始日志没有逐标记数据，无法逐条还原这 61 份报告。

**壁纸让位只值得先在通知中心试。** 在上述 3 段内，82 笔壁纸任务的 `Q` 记录前 50 ms 都有合成器提交，69 笔在 `Q` 时还有 3 笔旧任务未完成。对 R109 同方向、同阶段的 23 段复算，分别是 576/576 和 565/576。`Q` 晚于排队检查，这些是有机会影响的样本，不能当成实际让位次数。R123 控制中心对应的 3 段里没有壁纸任务，合成器占用 GPU 731.226 ms，下一笔提交之前的空档合计 247.605 ms。

R122 私有缓存中与采样的 2,441、2,404、1,799 条指令片元程序吻合的三条记录，`loops` 都是 1。#107 只比较无循环程序。保留下来的 4 次换序比较均被拒绝，涉及 990 和 810 条指令。新诊断在单循环长程序首次编译时最多额外比较 8 次，`driver_profile.py` 单列循环体指令、空操作、估计等待及编译用时，保留原结果用于执行和缓存。正式图形候选另将 `fast_asin`、`fast_acos` 的末段改为融合乘加。主机与 #117 的 143,969,600 次二进制单精度结果逐位一致；还要核对真机像素、指令和耗时。

**多任务测到一半退出的是手势助手。** R122 启动后 331.627 秒开始回收长期空闲进程。内核记录 `long-idle-exit 0 242s`，助手占 1,042 KiB。XNU 按[进程在该优先级停留的时间](https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/bsd/kern/kern_memorystatus.c#L6847-L6903)判断。R122 可管理内存 5,836 MiB，落在[默认 240 秒的档位](https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/bsd/kern/kern_memorystatus.c#L280-L339)。前一次动作在 326.766 秒已经正常结束，正在执行下一条手势也没能阻止回收。R123 的助手在 211.142 秒正常退出，尚未跨过这个门槛。长测须验证整个 600 秒动作期间的进程状态和完整输入。

## 7. 一次只改一个变量

`tools/ramboot.py` 在 16 GiB 原生 4× 双缓冲、直出、按需刷新、带电量读取的定时手势配置下接受 `--perf-trial 名称`，GPU 动态上限 1,100 MHz。省略此项保留四核、CPU 上限 2,500 MHz 和常规排队。`--motion-profile` 在试验组附带 GPU 时间线；正式组只用 `--gesture-timing`。各组用相同固件和同一版图形库；#116、#117 和本次 AIR 的 IR3 缓存分别训练。

| 名称 | 唯一改动与核对方法 |
|---|---|
| `cpu-observe` | 记录每核用尽时间片的界面相关线程次数，作为 CPU 对照。计数覆盖多个进程，不等于桌面主线程驻留时间。 |
| `ceiling` | 只将动态上限设为 3,100 MHz，两组最高可选 3,072 MHz，触摸保底仍为 2,400 / 2,438 MHz。 |
| `foreground` | 同一上限，仅在起手后 550 ms 内、对应核组最近 50 ms 有界面时间片耗尽、最高温度有新读数且低于 65°C 时放行额外档位。连续滑动不续期。 |
| `placement` | 按实际物理核组给未绑定的普通 UI 线程提示空闲超大核。只在两组凉、无降档、超大核频率请求不低于大核时提示。XNU 最终选核，提示最多有效 100 ms。 |
| `seven` | 同频交给 XNU 七核，单独核对启动核、在线核数、回到加载器以及热机表现。 |
| `poster-room` | 合成器最近 50 ms 有成功提交时，壁纸按三笔而非四笔检查队列空位。仍等固定的老任务，硬件队列深度和完成顺序不变。 |
| `ab-probe` | HFI 2.7.1、速度分组 232 下查 GMU 属性 122，保留峰值请求。诊断时对比实际活动计数与起止跨度，读取两条 AXI 通道的读写和饥饿计数。 |
| `ab-load` | 仅匹配查询返回数据 1、错误 0 时，按活动比例分八档附加平均带宽请求。受当前温控档的峰值限制。同频更新遇到在途任务就让行。要先看到固件确认的请求，再比较性能。 |
| `draw-slots` | 仅合成器在一次 Metal 提交内复用绑定表。前一笔在六类绑定上都不超过 8 项时，下一笔清零 768 字节；首笔和大表之后清零 3,072 字节。每笔重新读资源和偏移。 |

总线依据：[原厂读写、等待事件选择](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno.c#L1964-L2002)、[Gen8 寄存器](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/gen8_reg.h#L1260-L1306)、[计数器选择与使能](https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno_gen8_perfcounter.c#L132-L188)。仅诊断组在 GPU 电源已持有且计数器空闲时启用，最多 1,024 个窗口。`dispatch_profile.py` 的 `bus_with_gaps_and_tail` 仅保留完整窗口，按结束时间和长度匹配。计数保持原始单位，不折算为 DDR 实测 GB/s 或阻塞毫秒；带宽请求单列。恢复后重新查询，跨恢复、倒退和不稳定的计数不拼接。

## 8. R124 / R125：优先选空闲超大核

**这组结果不足以把选核提示设为默认。** 两次独立 RAM 启动，内核 [#118](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/49524820880)，图形 #116，显示与手势 #106，R122 的 712 条只读 IR3 缓存。核对了内核和助手镜像的散列、系统盘分块清单与动作顺序。启动参数只差时间和 `cpu-observe` / `placement`，均为四核、2,500 MHz 动态上限、GPU 上限 1,100 MHz，均确认 120 Hz 和 LTPO。两次都正常返回 RR A。

| 场景 | 对照：平均 / 1% Low（FPS） | 优先选核：平均 / 1% Low（FPS） | 接触中最长帧间隔（ms） |
|---|---:|---:|---:|
| 通知中心 8 次 | 64.22 / 12.71 | 64.58 / 14.20 | 99.34 → 107.63 |
| 控制中心 8 次 | 66.36 / 16.10 | 65.31 / 16.11 | 74.53 → 74.53 |
| 桌面翻页 6 次 | 110.59 / 27.30 | 111.03 / 24.16 | 57.99 → 74.52 |

这些是带逐笔日志的短诊断。平均按接触总时长计算；1% Low 分别只取最慢的 2、2、3 个接触内间隔。单次接触都短于一秒，不拼成滚动秒成绩。两轮起始桌面截图分别有一块、两块空白小组件。四份完整 CPU 温度报告均无 ≥70°C 的采样，不过超大核组峰值从 64.5°C 升到 68.3°C，超过选核提示要求的 65°C。

**提示大多在两个面板测完后才生效。** R125 的四个约 30 秒报告分别记录 0、0、2、123 次更改选核提示。通知中心在启动后 127.592～136.019 秒，第二个报告结束于 138.867 秒。第三个报告覆盖控制中心、点设置和上滑，第四个报告覆盖桌面翻页与进入资源库。提示次数不等于线程实际迁移次数。

- **设置：** 松手到下一次确认送屏为 422.984 → 433.614 ms。跨松手的完整间隔为 463.552 → 455.274 ms，其中 GPU 空闲且下一笔工作还未提交的部分为 444.329 → 444.657 ms。桌面主线程最长一轮为 276.879 → 278.054 ms。两次最终均进入设置，第一笔送屏不等于应用已可用。
- **通知中心：** 重复下拉的三段松手后 350 ms 共送屏 53 → 50 次。GPU 在合计 1,050 ms 内执行 1,049.686 → 1,048.830 ms，壁纸占 604.351 → 615.360 ms。
- **实际画面：** 两次请求多任务后都回到桌面，排除多任务卡片成绩。两次均经第二页进入分组资源库。组内滑动前后缩略图主体几乎相同，反向滑动打开了字母搜索和键盘，不能据此给分组连续滚动打分。

复算时依次使用序号 1 `notices-eight`、2 `control-eight`、3 `action-settings`、4 `action-switcher`、5 `desk-six`、6 和 7 `action-library`、8 `action-groups-down`、9 `action-groups-up`。面板抬手后取 350 ms，单动作取 900 ms。两轮均取能覆盖该动作的第一份完整记录。

## 9. A830 首段自研指令与壁纸优化

[构建 #119](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/49537173076) 的[图形改动](https://github.com/EriDeLee/hackios-oneplus-13/commit/e8dcccb689448d5861d6a3dec0ea27975da63e39)有两处会改变壁纸程序。图标服务的回收试验有独立开关。实际送屏、画质和耗时待测。

内核和图形库均已构建通过。五份归档的 SHA-256 与 GitHub 记录一致。内核与 #118 逐字节相同，图形包变化限于两个 Metal 入口、AIR 和构建记录。新 AIR 标识为 `ecacce3a-839b-3076-ae93-63e061118cbb`。Windows 在内存中完成了 6 种助手镜像 × 10 种启动参数的组装和读回，旧版 IR3 被拒绝。离屏参照程序与 #111 相同。

### 直接绘制指令

[专用编码器](../userland/dodge_pm4.h)能写出 A830 的 `CP_DRAW_INDX_OFFSET`，覆盖单实例三角形、16 位和 32 位索引三角形。非索引时首顶点由前面的 VFD 状态提供；索引时首元素、基址字节偏移和资源剩余元素数分开处理。长度、地址进位、对齐或容量不合格时不写任何字。

主机以 Mesa 26.2.5 的 `draw_emit`、`max_indices`、`fd_pkt7`、`__reloc_iova` 和 `pm4_pkt7_hdr` 作对照。字段按 `adreno_pm4.xml` 构造，命令缓冲区和资源挂接由主机模拟。三种路径各 65,536 组，共 **196,608 组逐字节相同**。另测越界拒绝、跨 4 GiB 地址进位、缓冲区换段和单比特差异。[仓库内的独立测试](../tools/test_dodge_pm4.cpp)检查包格式、奇偶校验和边界。

诊断时，Freedreno 在准备好资源、状态和屏障后照常生成指令。[比对点](../tools/patch_dodge_roles.py)在写完当前指令之后、后续写入之前。自研结果只进临时数组，核对新段末尾的 4 或 8 个字。前 32 次和此后每 509 次抽样，按进程和序号匹配片段程序。`driver_profile.py` 分开报跳过、相符、不符、尾部不足和缺失片段记录；`motion_profile.py` 在有效的 `poster_passes` 里附上 `sampled_packet`。一个完整绘制阶段可含多笔绘制，不能把整段耗时算给抽中的指令。**实机仍由 Freedreno 生成并提交；专用后端尚未接管。**

### 减少串行计算和循环等待

- 本地核对的六个壁纸片段模块各有两次标量 `fast_atan2.f32`。[新的角度计算](../userland/dodge_air_atan2.inc)先用较小的绝对值除以较大的绝对值，把比值限制到 0～1，再并行计算三组二次式。普通 `atan2`、向量、半精度和其他进程仍走原路径。对比原 AIR 原点处理和 Mesa 两层反正切，构造表达式的操作数 **50 → 39**、最长依赖链 **26 → 17**、串联倒数 **2 → 1**。这些数字取自优化前的表达式。
- [主机测试](../tools/test_dodge_air_angles.c)覆盖符号零、四个象限、无穷、NaN、极小值、缩放边界及八分区交界。25,166,848 组输入中，25,101,456 组有数值结果，和双精度 `atan2` 舍入到单精度的结果最多差 2 ULP。A830 的硬件倒数、极小值处理和最终像素要另验。
- R122 缓存有四份非分箱程序满足初步形状条件，指令槽数为 1,799、2,441、2,404、2,395。只在已分配寄存器的三个热点程序局部移动算术指令，模型仅找出 3、1、1 个可省的等待槽。新方案改在[分配寄存器前](../tools/patch_dodge_schedule.py)试排：只有原选择需要等、且存在不增加存活寄存器的就绪算术指令，才让后者先做。保留 Mesa 的依赖检查、延迟规则和最终合法化。131,072 组模拟候选各测 8 种条件，改变的 12,529 次选择全部符合这两项条件。
- 每进程最多试编译 8 个匹配的单循环程序，缓存命中时跳过。只有壁纸进程的安全片段允许采用。要求循环内至少少 8 个等待槽，循环内外的有效工作量分别相同，两种延迟估计和循环外等待均不增加，寄存器、并发度、输入输出和同步等通过[二次检查](../userland/dodge_ir3_schedule.h)。失败即取原程序。`IR3 loop v2` 分开报是否允许采用、是否实际采用和额外编译时间。用这一版 AIR 重新训练私有 IR3，再和各自缓存匹配的旧版同频对照。

### 点设置时图标服务的停顿

下表以按下为零，单位 ms。`tl: cb` 在驱动提交完成后记录时间，按同进程、同提交号匹配 `rd out`。`Q` 是内核发布工作后的记录。只取首次点设置的完整动作窗口。

| 轮次 | 桌面主线程长回合起止 | 图标绘制耗时 | 图标服务首个 Q | 同提交号的 cb 报告 | 抬手后首次送屏 |
|---|---:|---:|---:|---:|---:|
| R123 | 84.521～410.638 | 98.913 | 448.333 | 448.344 | 538.160 |
| R124 | 86.149～363.028 | 93.354 | 416.922 | 416.931 | 496.791 |
| R125 | 82.745～360.799 | 136.378 | 479.936 | 480.051 | 507.439 |

R122 的 140.984 ms 绘制在首次按下后 25.348 秒才出现报告，落在两次点设置之间，排除。上表主线程的起止时间包括等待，实际使用了多少 CPU 需看新采样。图标服务在这三笔提交前各有 13.649、10.900、13.801 秒没有新 GPU 提交，期间连续的每秒心跳也记录了零提交。相邻统计里有 1,649、1,561、1,672 个缓冲区过期，关闭调用合计 99.406、94.228、135.525 ms。统计窗口跨越多次请求，具体落在哪笔绘制里要看同线程记录。

[回收试验](../tools/patch_dodge_icons.py)只对 `iconservicesagent` 生效，默认关闭。诊断对照组用 `--gesture-test --profile-gpu-passes --icon-expiry observe`，试验组仅将 `observe` 改为 `idle`。正式计时两组都关闭 GPU 逐笔诊断，仅试验组加 `--icon-expiry idle`。

1. 复用已有的 250 ms 观察线程。最外层提交结束 1 秒后开放 10 秒窗口，有下一笔提交就取消后续批次。拿不到 AIR 锁就让行。每次唤醒至多 12 批，已用 8 ms 时不再开下一批；单次关闭本身可能更慢。
2. 每批最多检查 128 项、回收 16 张或 8 MiB。只收原缓存已经判为过期、无引用、GPU 已用完的私有图片。保留原有分配失败清空、普通到期和设备销毁。主机模拟中，若同一尺寸队首积累 128 个不合格对象，后面的图片仍等常规清理；其余尺寸可继续处理。
3. `python tools/motion_profile.py LOG action-settings 3` 查看 `icon_service`。仅把同一线程且完整落在绘制内的同步关闭计入该笔。`close_in_lift_gap_us` 取与跨松手间隔的交集；有双边时钟校准时，`close_in_lift_gap_before_q_us` 再取与 GPU 空闲且尚未记录新 Q 部分的交集。两者都已包含在总间隔内。`python tools/driver_profile.py LOG` 可核对空闲回收和常规关闭的次数、总时长、最慢批次及不完整记录。

## 10. 第二次拉下控制中心的长间隔

**8 轮都在第二次下拉末段出现一次 74～99 ms 的送屏间隔。** 用旧记录定位：跳过首次下拉，从每次按下后 320 ms 到松手，在相邻两次确认送屏均落入这段时间的情况下，列出 ≥50 ms 的间隔。5 轮长场各有 23 次重复下拉，3 轮短场各有 3 次。8 次第二次下拉都命中，后续 116 次均未命中。另查这 124 次跨松手的间隔，最长 24.880 ms。这个窗口用于定位，计分仍保留全部时间。

| 轮次 | 间隔开始距按下（ms） | 完整间隔（ms） | 其中等下一张图提交给显示（ms） |
|---|---:|---:|---:|
| R109 | 373.218 | 74.494 | 57.875 |
| R114 | 364.954 | 82.817 | 62.834 |
| R115 | 366.741 | 82.766 | 69.032 |
| R116 | 362.160 | 74.509 | 52.762 |
| R117 | 344.375 | 99.322 | 77.586 |
| R123 | 355.778 | 74.534 | 56.813 |
| R124 | 363.326 | 74.535 | 53.697 |
| R125 | 367.895 | 74.535 | 56.714 |

R123～R125 在这次停顿前后的两笔合成器 `Q` 相隔 70.229、69.691、67.133 ms；三次动作的输入采样最大迟到都小于 3 ms。显示端等 GPU 就绪只占 6.077、6.816、6.346 ms。下一步要核对合成器收到图层更新和开始编码的时间，以及面板拉到底时是否仍有画面变化。仅凭送屏间隔无法判定是哪一层停更。

这也区分了另一种现象：这三轮共 9 次重复下拉，在按下后 80～120 ms 都有桌面主线程的长回合，持续时间中位数 83.542 ms，状态栏布局记录为 0 次。其间合计仍有 90 次确认送屏，时间与上表的长间隔错开。不能把整段主线程时间都算成掉帧。

复算使用 `gesture_timing.capture_motion(..., 350000)`，只看 `touches[2::2]`，按本次 `down` 裁剪，传送结束时间精确匹配 `slow_frames`，阶段取 `interval_stages`。长场序号 R109 为 1，R114～R117 为 4；短场 R123～R125 为 2。跨松手的间隔取对应 `posts` 的第一项减本次接触最后一项。

## 11. 离屏绘制与系统合成器

[#120](https://github.com/EriDeLee/hackios-oneplus-13/actions/runs/49552302276) 修正了一个会漏掉壁纸大网格的条件。AIR 对所有索引绘制开启图元重启：16 位用 `0xffff`，32 位用 `0xffffffff`。#119 的旁路比对遇到这个开关就跳过。重启值在绘制指令之前单独写入，新版保留设置并检查它与索引宽度是否匹配。使用该开关重测，主机上 196,608 组与固定版 Mesa 的 `draw_emit` 逐字节一致。

内核、图形库和离屏程序构建成功，核过 5 份归档、签名和内部文件散列。内核与 #118 逐字节相同。新 AIR 标识 `d7df5052-3461-3ee6-95e9-f6b439302fd1`，需单独训练缓存。Windows 在内存中完成 61 组 APFS 和启动包读回，含 1 组专用离屏镜像。该镜像拒绝混入另外 9 项性能试验。真机像素、绘制耗时与桌面交互还没有 #120 的测量结果。

### 哪些绘制真的交给新编码器

只有独立的 `dodge-offscreen` 进程能申请一次[对照绘制](../userland/dodge_pm4_draw.inc)。按上下文记录设备、模式和几何条件，不接收外部地址或指令。绘制发生在 Mesa 跟踪资源、设置顶点和图元重启状态、发出屏障之后。索引缓冲区必须已经属于当前批次，四个输出均为本地单采样目标。余量不足由原驱动扩容并绘制一次，该次对照判失败。自研指令一旦写入不再补画。故障处理、完成通知和读回仍走原路径。

主机用真实的 `draw_emit`、`fd_pkt7` 和地址换算，配合 XML 字段和模拟命令缓冲区，跑了 6,144 组“核对原指令 → 通用绘制 → 专用绘制”和 6,144 组回退。覆盖换段、索引未挂接、目标被共享、偏移不符、附件不匹配以及多采样。此处只验证了指令、写指针和资源条件。

### 真机顺序

1. `build_images.py` 在专用助手镜像的参数中加入 `--gesture-test --offscreen-reference PATH --offscreen-pair`。用同一版签名程序、注册库和 AIR。它替代手势助手，普通镜像和仅放入参照程序的镜像都不会执行对照。
2. 使用原生 4×、16 GiB、双缓冲、直出、按需刷新和电池遥测的 RAM 配置，带 `--gesture-test`，关闭手势计时与性能试验。桌面稳定、输入空闲后，`python tools/ramboot.py request-offscreen-pair` 只请求一次。程序只接受本次启动后的第一条固定命令，开机 300 秒后停止接收，执行中每笔绘制前检查命令和 120 秒期限。
3. 先验证分配、清空后重建、覆盖拷贝和边界，再用 64×64、1440×3168 两种尺寸各画普通矩形网格、16 位和 32 位索引网格。每个形状先检查 Mesa 实际生成的包和四个输出。通过后才允许专用指令进入命令缓冲区。两路分别读回独立输出，一面核对 CPU 预期，一面逐字节互比，包括遮罩、裁剪外区域、行尾和前后保护区。
4. `python tools/pm4_pair.py LOG` 只接受同一进程的完整 30 组结果。排除每种形状首组，剩下各 4 组交替先后，分别统计从创建命令缓冲区到提交返回、到完成的时间。读回和像素对照在计时区间外。不能用这 24 组替代日常界面的性能验收。

### 系统绘制的改动

[合成器片段布局](../userland/dodge_fragment.inc)只保存管线声明的资源位置和顺序。常见组合是纹理在槽 3，采样器在槽 0。最多四个直接常量缓冲区和一张普通纹理可复用本次校验结果；每次重读偏移、同步别名、检查纹理视图并处理空槽。多平面、间接参数、折叠常量、复杂采样等走通用路径。对照 #119，820 份阶段布局和 262,144 组混合输入的调用摘要、拒绝结果与读写观察一致。主机对 208 对合成器布局交替测了 14 组，包含构造输入和模拟回调的中位数为 223.87 → 219.97 ns，10 组较快。手机耗时和命中比例待测。

诊断镜像用 `driver_profile.py` 看 `fragment_bindings`。用 `motion_profile.py LOG control-eight 2` 查看第二次下拉（第 3 次接触）的 `long_gap_commits`。它把相邻提交之间实际记录到的部分裁剪到接触内 ≥25 ms 的送屏间隔，分为新缓冲区请求前、取得队列槽、记录、进入提交、回放和冲刷。提前开始录制的部分不重复计时，异步延后和未覆盖区间单列。这些是时间重叠，不能把相邻的提交当作某帧的实际来源。

## 12. R128～R131：首轮真机离屏结果和界面诊断

四次独立 RAM 启动均使用 #120 内核和图形、#106 显示，最后确认回到 RR A。原生 1440×3168、4×、120 Hz、LTPO，GPU 动态上限 1,100 MHz。四轮均未记录 GPU 恢复、终止、直接送屏失败或桌面退出。

### R128：自研绘制指令已执行，像素通过，速度未定

验证了 6 张清除和拷贝图，像素及保护区错误均为 0。两个原生纹理占 37,519,360 字节，创建视图后活跃分配保持 54,345,728 字节；清空再恢复的纹理末像素为 0。随后 6 种形状 × 5 对绘制全部完成，4 个输出各自符合预期且两路逐字节相同。排除每种形状的首对，表中为从取命令缓冲区到完成的墙钟时间，单位 μs。

| 尺寸 | 索引 | Mesa 中位 | 自研中位 | 逐对差值中位（自研减 Mesa） | 自研较快 |
|---|---|---:|---:|---:|---:|
| 64×64 | 无 | 1,221.062 | 1,310.646 | +89.583 | 2/4 |
| 64×64 | 16 位 | 1,214.812 | 1,392.667 | +65.312 | 1/4 |
| 64×64 | 32 位 | 1,510.125 | 1,549.917 | +69.583 | 2/4 |
| 1440×3168 | 无 | 4,440.750 | 3,968.729 | −127.458 | 2/4 |
| 1440×3168 | 16 位 | 4,472.583 | 4,768.438 | −42.542 | 2/4 |
| 1440×3168 | 32 位 | 4,573.625 | 4,291.062 | −131.021 | 3/4 |

原生尺寸 12 对中 7 对完成更早，最慢的一对自研多花 8.943 ms。样本少、波动大，继续保留系统界面的通用提交。R129～R131 的实际壁纸抽样每轮都有 18 笔 21,600 索引、3 笔 8,640 索引和 10 笔 6 顶点绘制与自研编码一致，另有 7 笔 4 顶点绘制跳过。

### R129～R131：短诊断，不能作正式成绩

R129 训练并验收 717 条 #120 IR3 缓存。7 次单循环候选全部未采用，两进程合计额外编译 279.828 ms。R130 与 R131 使用这份相同的只读缓存，均未再记录单循环试编译。记录的桌面小组件初始状态有差异。以下是接触内平均 / 1% Low（FPS）；两面板的 Low 各取 2 个间隔，桌面各取 3 个。

| 场景 | R129 训练 | R130 常规回收 | R131 空闲回收 |
|---|---:|---:|---:|
| 通知中心 8 次 | 66.37 / 13.42 | 67.08 / 39.13 | 62.81 / 26.78 |
| 控制中心 8 次 | 65.28 / 16.11 | 63.54 / 8.29 | 66.66 / 14.21 |
| 桌面翻页 6 次 | 111.37 / 36.24 | 111.07 / 36.24 | 113.49 / 39.74 |

R130、R131 的动作 1～3 相同。R129、R130 请求多任务均回到桌面，资源库反向滑动均打开字母搜索和键盘；R131 从设置直接回桌面。多任务切换和分组连续滚动不计分。

**点设置。** 从按下到松手后 900 ms，R130 图标服务提交 2156 的一次绘制用了 510.351 ms，同一线程在里面关闭 1,919 个过期缓冲区用了 437.546 ms。R131 在按下前 15 秒的 132 批中回收 2,086 个；同一动作窗口中只记录一批 6 个同步关闭，耗时 0.422 ms。图标服务首个 `Q` 相对按下从 844.148 提前到 316.301 ms，桌面从 896.951 提前到 352.990 ms。

**屏幕停顿仍在。** 同一窗口中相邻确认送屏的最长间隔为 R129 405.556、R130 380.829、R131 430.448 ms。R130 的最长间隔在按下后 98.024～478.853 ms，同步关闭在 406.062～843.609 ms，两者只重叠 72.791 ms。R131 最长间隔跨松手，其中 411.483 ms 是 GPU 空闲且未记录下一笔提交。不能把关闭调用的耗时差当作启动加速。

**控制中心。** 第二次下拉末段的间隔依次为 66.230、74.592、82.829 ms，其中 48.021、56.394、62.620 ms 落在合成器取得命令缓冲区后、进入 `commit` 前。这里包含录制期间的等待。R130 首次下拉另有 157.291 ms 的间隔，136.315 ms 在新缓冲区请求前。两类停顿应分开查。

**通知中心。** 三轮重复下拉的三段松手后 350 ms 分别确认送屏 54、54、51 次，壁纸执行 600.114、597.769、595.596 ms。每轮都有 5 个完整的绘制阶段与实际片段及指令匹配，耗时 2.257～5.199 ms，每阶段包含 3 或 4 笔绘制。壁纸阶段耗时仍占主导。

## 13. R133～R135：正式复测及带宽实测

[真机结果与恢复记录](overnight-2026-12-16.zh-CN.md)列出与 R117 同口径的四项成绩、两个面板的首帧等待，以及管理固件的应答和带宽对照。R129 的单循环换序没有带来收益，后续版本取消该试编译。第 9 节的[试排实现](https://github.com/EriDeLee/hackios-oneplus-13/blob/66091683d7bc5b2883972a7fdf8378254c49046f/tools/patch_dodge_schedule.py)和[采用条件](https://github.com/EriDeLee/hackios-oneplus-13/blob/66091683d7bc5b2883972a7fdf8378254c49046f/userland/dodge_ir3_schedule.h)以 #120 为准。

## 复算口径

```text
python tools/dispatch_profile.py R109_LOG notices-48 2 --post-ms 350
python tools/dispatch_profile.py R109_LOG control-48 1 --post-ms 350
python tools/dispatch_profile.py R117_LOG control-48 4
```

`LOG` 取覆盖该次动作的本地日志，滚动快照按时序用 `--next PATH` 追加。工具要求连贯的送屏批次。`cpu_requests` 从首次按下到末次抬手，首条变档前记为未知。`groups` 按方向、首次或重复、移动或停住、抬手后分别统计；跨边界的长间隔不计入内部慢帧。

`control_pulls` 按下拉顺序保留各次[交互入口](../userland/dodge_today.inc#L1156-L1174)的计时。取第二项起的各列中位数即可复算第 1 节。缺失、跨越抬手或有多个入口的记录留空。R116 有 24 个面板起点，但只有 12 次完整的入口耗时。

`Q` 是内核已经发布命令后写日志的时刻。`wall_us` 先按 GPU 开始和结束切出执行区间，再按 `Q` 把其余空档分为 `before_q` 和 `after_q`。`older_at_q` 按提交时未结束的前序笔数分组，落在时钟误差带内记为未知。仅有开机时钟锚点或没有 GPU 日志时，工具不输出这些细分项。`stable_shapes_with_gaps` 用同一 GPU 时钟的开始与结束时间相减，按第 3 节口径列出至少有两档记录的任务组。

已用 7 轮保存记录复算 22 场、613 次接触。R109 和 R110 的阶段窗口共覆盖 24,892 笔提交，2,445 个带分段记录的内部慢间隔全部对上来源。这里包括 R109 抬手后 350 ms；[原有按住计分](a830-performance-plan.zh-CN.md#r117-最终计时)单独保留。

[oos]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/commit/5660ca564f2f9aadc31e063c327f7efa43acff65
[kgsl-jobs]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno_hwsched.c#L685-L692
[kgsl-submit]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno_gen8_hwsched_hfi.c#L3325-L3441
[kgsl-vote]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno_gen8_hwsched.c#L1204-L1263
[kgsl-bus]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/governor_gpubw_mon.c#L89-L208
[kgsl-open]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno_gen8_hwsched.c#L332-L349
[kgsl-table]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno_gen8_gmu.c#L2402-L2405
[kgsl-encode]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno.c#L3515-L3560
[kgsl-preempt]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno_gen8_hwsched_hfi.c#L1817-L1869
[kgsl-active]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno_gen8_hwsched_hfi.c#L153-L180
[kgsl-counters]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-kernel/adreno.c#L1964-L2014
[stock-bin]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-devicetree/gpu/sun-v2-gpu-pwrlevels.dtsi#L361-L405
[stock-clock]: https://github.com/OnePlusOSS/android_kernel_modules_and_devicetree_oneplus_sm8750/blob/5660ca564f2f9aadc31e063c327f7efa43acff65/vendor/qcom/opensource/graphics-devicetree/gpu/sun-gpu.dtsi#L190-L192
[pad-ring]: https://github.com/yzddmr6/onepluspad-2pro-macos/blob/2e1206b2e101802e85bbc3bed022e8c710e6ea5b/drivers/soc/gpu/Sm8750Gpu/adreno830/Adreno830Start.cpp#L1152-L1159
[pad-clock]: https://github.com/yzddmr6/onepluspad-2pro-macos/blob/2e1206b2e101802e85bbc3bed022e8c710e6ea5b/drivers/soc/gpu/Sm8750Gpu/adreno830/platform/sm8750/Sm8750GpuPower.c#L324-L331
[pad-query]: https://github.com/yzddmr6/onepluspad-2pro-macos/blob/2e1206b2e101802e85bbc3bed022e8c710e6ea5b/drivers/soc/gpu/Sm8750Gpu/adreno830/A830Hfi.cpp#L465-L472
[pad-table]: https://github.com/yzddmr6/onepluspad-2pro-macos/blob/2e1206b2e101802e85bbc3bed022e8c710e6ea5b/drivers/soc/gpu/Sm8750Gpu/adreno830/platform/sm8750/Sm8750Rpmh.c#L387-L432
[pad-vote]: https://github.com/yzddmr6/onepluspad-2pro-macos/blob/2e1206b2e101802e85bbc3bed022e8c710e6ea5b/drivers/soc/gpu/Sm8750Gpu/adreno830/A830Dcvs.cpp#L719-L761
[xnu-queue]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/adreno8/adreno8.c#L64-L73
[xnu-clock]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/adreno8/adreno8_cx.c#L643-L665
[xnu-bw]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/adreno8/adreno8_hfi.c#L551-L580
[xnu-ack]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/adreno8/adreno8_hfi.c#L311-L338
[xnu-pll]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/adreno8/adreno8_rpmh.c#L333-L357
[xnu-preempt]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/adreno8/adreno8_hwsched.c#L136-L170
[xnu-memory]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/iokit/Kernel/AnnibaleGPUMemory.inc#L70-L130
[xnu-retire]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/adreno8/adreno8_hfi.c#L138-L198
[dodge-touch]: ../kernel/files/bsd/dev/dodge/dodge_synaptics.c#L291-L305
[loader]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnuloader/loader_05_layout_run_kernel.inc#L902-L961
[boot]: ../tools/ramboot.py#L94-L98
[desktop]: https://github.com/EriDeLee/hackios-oneplus-13/commit/995ecf92103f738505eedd314c3faf0aedc27973
[battery]: https://github.com/EriDeLee/hackios-oneplus-13/commit/fd7d36685d29fbc915a4a900c065d3551320c0e3
[board]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu26/patches/71-pexpert%25pexpert%25arm64%25board_config.h.patch
[topology]: https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/osfmk/arm64/machine_routines.c#L1181-L1263
[cpu-level]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/annibale/annibale_cpufreq.c#L386-L465
[cpu-heat]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/annibale/annibale_cpufreq.c#L503-L546
[k90-cpu]: https://github.com/iola1999/hackios-redmi-k90-annibale/blob/e5583d305f5ac723df5d60fedc8b79508cd31ac6/docs/analysis/2026-12-01-rca-eng16-cpus-ab.md
[k90-preempt]: https://github.com/iola1999/hackios-redmi-k90-annibale/blob/e5583d305f5ac723df5d60fedc8b79508cd31ac6/docs/analysis/2026-12-01-rca-x4-preempt-gpu-crash.md
[helper]: ../tools/build_images.py#L1912-L1923
[ucode]: https://github.com/iola1999/hackios-xnu-kernel/blob/6d823338cce25fc60fc82036db2eb1f57197d63b/xnu/files/bsd/dev/adreno8/adreno8_gpu.c#L165-L189
