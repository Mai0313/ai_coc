<div align="center" markdown="1">

# AI CoC

[![PyPI version](https://img.shields.io/pypi/v/ai_coc.svg)](https://pypi.org/project/ai_coc/) [![python](https://img.shields.io/badge/-Python_%7C_3.12%7C_3.13%7C_3.14-blue?logo=python&logoColor=white)](https://www.python.org/downloads/source/) [![uv](https://img.shields.io/badge/-uv_dependency_management-2C5F2D?logo=python&logoColor=white)](https://docs.astral.sh/uv/) [![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff) [![ty](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ty/main/assets/badge/v0.json)](https://github.com/astral-sh/ty) [![Pydantic v2](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/pydantic/pydantic/main/docs/badge/v2.json)](https://docs.pydantic.dev/latest/contributing/#badges) [![tests](https://github.com/Mai0313/ai_coc/actions/workflows/test.yml/badge.svg)](https://github.com/Mai0313/ai_coc/actions/workflows/test.yml) [![code-quality](https://github.com/Mai0313/ai_coc/actions/workflows/code-quality-check.yml/badge.svg)](https://github.com/Mai0313/ai_coc/actions/workflows/code-quality-check.yml) [![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/Mai0313/ai_coc) [![license](https://img.shields.io/badge/License-MIT-green.svg?labelColor=gray)](https://github.com/Mai0313/ai_coc/tree/main?tab=License-1-ov-file) [![PRs](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](https://github.com/Mai0313/ai_coc/pulls) [![contributors](https://img.shields.io/github/contributors/Mai0313/ai_coc.svg)](https://github.com/Mai0313/ai_coc/graphs/contributors)

</div>

一个 Windows 命令行工具, 用来玩跑在 MuMu 模拟器 12 或雷电模拟器 14 里的《部落冲突》。画面识别是它自己做的, 读到什么就转成 ADB 点击, 并在下一张截图上确认结果。Gemini 每一场只被问一个问题: 这个村庄该怎么打。

其他语言版本：[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md)

## ✨ 功能

**自己打资源。** 搜索对手, 跳过战利品不到门槛的, 十秒左右把整支军队放下去, 打完回营再来下一场, 仓库满了自己停。画面识别是在本机做的而不是送出去问: 战利品面板、兵力条、卡片行全部靠模板匹配, 所以跳过一个对手不花钱, 一场战斗也不会卡在网络上。

**照写好的计划打, 你要它问才问 Gemini。** 每个村庄用 `plans` 设置指到的那一份计划 (一个看得懂、改得动的计划文件), 画面判读、军队跟下兵都在本机做。把某个村庄设成 `ai`, 它才改成每一场问 Gemini 一个问题, 而且是在对手已经通过门槛之后才问: 这个村庄该怎么打。它回答投兵线的两端、每瓶狂暴跟冰冻的落点, 还有每张英雄卡是谁。没有 API key 的话那个村庄改打它写好的计划, 其他功能照常。

**把打到的花掉。** 建筑、英雄、研究、宠物跟城墙由 agent 通过建造面板升级, 用的是 `tap`、`swipe` 跟 `confirm`。城墙付钱的当下就升级完成, 不占工人也不跑计时器, 所以仓库满了就是它的出口。

**顾着村庄不停摆。** 收采集器、读每个工人在盖什么还剩多久、有人在部落聊天室要兵就捐给他。

**自己爬得回来。** 挂太久被踢掉的连线会自动重开游戏继续跑, 不管当下在跑哪个循环。服务器没回应的时候会等它回来, 而不是一直对着载入画面乱点。

从游戏取出的村庄 JSON 会保留看不懂的字段跟 `data_id` 而不是直接失败, 段落也是读出来的而不是写死一份清单。

## 📋 环境需求

- Windows。程序要调用 `mumu-cli.exe` 或 `ldconsole.exe`、用 `winreg` 读注册表、用 `ctypes.windll` 读写剪贴板, 这些在别的系统上都不存在
- [MuMu 模拟器 12](https://www.mumuplayer.com/) 或 [雷电模拟器 14](https://www.ldmnq.com/), 装好部落冲突, 分辨率 1600x900。雷电要在设置里打开 ADB 调试 (本地连接)
- 一把 Gemini API key, 存在下面那份配置文件的 `gemini.main.api_key`。它只回答一件事: 每场的战术。没有它的话进攻循环会退回固定战术, 其他指令本来就不会问它任何事

## 🚀 安装与运行

从 PyPI 运行, 不留任何东西在系统上:

```bash
uvx ai_coc --help
```

或者正常安装:

```bash
uv tool install ai_coc
ai_coc --help
```

每个 [release](https://github.com/Mai0313/ai_coc/releases) 都附了编译好的 Windows 可执行文件。

## 🎮 从终端玩

每一件事都是一个 sub-command; `ai_coc --help` 会列出全部。

### 打资源

```bash
ai_coc attack                    # 打一场
ai_coc attack --repeat 5         # 连打五场
ai_coc attack --repeat 0         # 一直打到某个仓库满为止
ai_coc stop                      # 打完当下这一场就收工
ai_coc giveback                  # 放掉这个 session 的保留, 把借来的模拟器还回去
ai_coc attack --stop-at 0        # 不管仓库多满都照打
ai_coc attack --repeat 0 --until-idle  # 这个村庄有工人或实验室闲着也收工
ai_coc attack --repeat 0 --until-idle builder  # 只看工人 (`lab` 只看实验室)
ai_coc attack --until-stars 15 --stop-at 0  # 打主村, 结算画面读到的星数加起来到 15 就收工
ai_coc attack --until-stars 15 --since <时间> --stop-at 0  # 那个时间起开跑的主村进攻读到的星数也算, 中断后同一行开回去只打剩下的
```

`stop` 在 `~/.ai_coc/state.json` 上做个记号就返回。循环在回合之间跟对手之间读它, 绝不会在战斗中途停, 所以最坏是多打一场: 打到一半弃权会把军队丢在场上, 游戏停在下一轮回不了家的画面。盯升级的也一起停; `ai_coc stop emulator` 或 `ai_coc stop watch` 只停其中一个。没有东西在跑的时候它会直接说没有, 而不是留一个没人会收的请求。

战利品门槛读配置文件, 也可以只盖过这一次。**不给旗标跟给 `0` 是两件事**: 不给是沿用配置文件的值, `0` 才是把那条门槛整个拿掉:

```bash
ai_coc attack --min-gold 800000
ai_coc attack --min-gold 0 --min-elixir 0 --min-dark 0    # 打第一个看到的对手
```

每个会看画面的指令都可以把它看过的画面全部留下来, 那是事后跟这场吵架的依据:

```bash
ai_coc attack --debug                # 循环自己读的每一张, 文件名就是它当下在问什么, log 也记到 DEBUG
ai_coc attack --debug --shot-every 4 # 另外每四秒再存一张
```

战术是一份文件而不是写死的常量, 所以打得好的那场可以重来, 打得烂的那场可以改。重播的时候完全不会调用 Gemini:

```bash
ai_coc attack --plan-out used.json    # 把这一场实际用的计划存下来
ai_coc attack --plan used.json     # 照那份再打一次, 改过的也算
ai_coc attack --plan ai            # 不管 `plans` 怎么设, 这次每场问 Gemini
```

### 收训练数据

```bash
ai_coc attack --repeat 0 --screens D:/dataset/screens              # 主村和夜世界: 这一趟的下兵前开局画面改存进这个文件夹, 不存到设置文件 `battle_screens` 的那一个
ai_coc dataset scout --dir D:/dataset/scout --count 200            # 只在主村: 每个对手的侦察画面存一张到自己的文件夹 (哪个磁盘都行) 就按下一个, 一场都不打
ai_coc dataset scout --dir D:/dataset/scout --count 200 --keep-gold 2000000  # 同上; 再搜一次金币会低于 200 万就先停
ai_coc dataset icons --dir D:/dataset/icons                        # 从游戏自己的文件切出主村和夜世界每张战斗卡片的图
ai_coc dataset buildings --dir D:/dataset/buildings                # 从游戏自己的文件切出主村和夜世界每栋建筑在地图上的样子, 每一级的每种外观
ai_coc dataset bubbles --dir D:/dataset/bubbles                    # 从游戏自己的文件切出建筑头上的采集器与提示气泡图
```

设置文件的 `battle_screens` 设了文件夹, 每一次 `attack` 就替检测模型的 dataset 存这些画面, 搭在正常打资源上, 主村和夜世界都能用, 不多拍截图、不多花金币或时间, 也跟 `--debug` 和 `--shot-every` 独立。每场下兵前镜头拉远后的画面 (主村以及夜世界第一、二阶段) 会存成 1600x900 无损 `<运行目录>-0001.png` 放进 `<battle_screens>/<YYYYMMDD>_attack_farming/` (开跑那天的日期; 带 `--screens` 的那一趟改放它给的文件夹), 不会覆盖已有文件, 同时维护同层的 `worlds.tsv` (`<stem>\t<day|night>`) 让两个世界共用同一个文件夹, 每张记进 `~/.ai_coc/runs.jsonl`, 结束时打印张数摘要; 写文件失败只记 warning, 不中断打资源。

`dataset scout` 每张都是完整的 1600x900 侦察画面, 无损, 等战利品面板画完才拍, 存成 `<运行目录>-0001.png` 一路编号放进 `--dir` (一定要给)。每张在 `~/.ai_coc/runs.jsonl` 也有一行, 写着路径和对手的战利品。每按一次下一个都要付一次金币搜索费, `--keep-gold` 是这一趟守住的底线。侦察倒计时万一跑完, 开打的那一场不出兵, 等它打完再回营。加 `--yield` 就跟打资源一样是可以借走的后台工作。

`dataset icons` 不碰画面: 它从模拟器读游戏自己的图档和贴图, 把战斗卡片上的每张图按游戏原本的大小画在透明背景上, 主村和夜世界都有: 部队和小队、超级兵种、法术、攻城机器、英雄和它的技能图、活动兵种。图放进 `--dir` (一定要给) 底下以游戏版本命名的文件夹, 按村庄和种类分开, 文件名是英文, 附一份 `manifest.json`, 按游戏的表写上每张的英文、中文名称和 data id, 还有一张把所有图排在一起的 `overview.png`。游戏更新后跑一次; 同一个版本再跑会把那个文件夹整个换掉。

`dataset buildings` 对村庄地图做同样的事: 每栋建筑按地图上的样子、按游戏原本的比例画在透明背景上, 主村和夜世界都有。看起来一样的等级并成一类, 用它涵盖的等级命名 (`Cannon_7-8`), 每一类画出游戏给它的每种样子: 炮塔 16 个方向、金矿或仓库空的、半满、满的, 有第二种模式的防御也画那种模式。城墙 (每一级的每个零件)、陷阱、障碍物、装饰和免费场景的村庄地面也一起切出来, 标上种类, 当合成画面的杂物和背景。图放进 `--dir` (一定要给) 底下以游戏版本命名的文件夹, 按村庄、种类、建筑分开, 附一份 `manifest.json`, 写上每张图的名称、data id、类别、涵盖的等级、哪种样子、占几格、锚点 (占地最后方那个角在图里的像素, 放到地图格子上用的), 以及一格是几个文件单位, 还有一张每类一张图的 `overview.png`。不碰画面。

`dataset bubbles` 从 `sc/ui.sc`、`sc/ui_bb2.sc` 与 `sc/medal_event_supertroop.sc` 切出 45 张组装好的建筑头上气泡图, 分六类 (`collector` 采集器、`marker` 标记、`notice` 提示、`event` 活动、`bar` 进度条、`text_bubble` 文字气泡: 主村和夜世界一般与满仓资源、宝库满、帮手就绪、钟塔加速、被攻击的圣水车、帆船标记、通用提示、活动徽章、进度条与文字气泡), 存进 `<--dir>/<游戏版本>/`, 附 `manifest.json` 与 `overview.png`。不碰画面。这些文件夹都不会被清掉。

### 把打到的花掉

```bash
ai_coc confirm --price 10800                 # 确认窗口要的价格刚好是这个才按确认
ai_coc confirm --price 1600000 --pay gold    # 从面板选起来的那面墙, 用金币付
ai_coc confirm --price 10800 --item "加农炮 12 级"  # 一样, 再把买的是什么记进记录给 tended 列
ai_coc listprice --day                      # 面板要的价格跟 search 的标价一样了: status 不再照之前的折扣估
ai_coc helper send apprentice 神盾勇者 --recurring  # 派建筑工人学徒 (assistant 是实验助手) 去帮日世界那件正在升的; --recurring 勾「将被指派直到升级完成」, 冷却完自己回去; 不花资源
ai_coc helper cancel apprentice              # 停掉它的连续指派: 正在做的这一小时照做完, 冷却完不再回去
ai_coc prospector                           # 从建造面板的英雄装备分页读三种矿石跟各自的上限; 不换
ai_coc prospector starry glowy              # 探矿者有空时把星矿换成紫矿 (shiny 蓝、glowy 紫、starry 星), 滑杆停在上限
```

升级都走建造面板, 城墙也是: `tap` 跟 `swipe` 负责点跟滚, 并留下按完的画面; `confirm` 是唯一会花钱的那一下, 只有确认窗口要的价格跟给的一样、而且是金币圣水黑水才按。加 `--pay` 时从面板点出来的城墙菜单开始: 那颗升级钮要的价格跟给的一样、而且买得起才按, 再按它跳出来的确认窗口或批次的对话框。

### 顾着村庄

```bash
ai_coc collect                        # 把有东西的采集器全部收掉
ai_coc status                         # 两个世界的升级实际几点好（药水算进去），加上这个世界的仓库、宝石、护盾和每日星星，每个世界印成一张表，每件附下一级要多少、要多久（照那个世界一天内最近一次实付的折数估），三小时内到点的都续升而仓库付不完的每一项另印一行，还有还在跑的药水，和每个世界用 `note` 记下的交代；--json 印字段
ai_coc status --last                  # 不碰游戏，从存下的最新导出印同样的表；--within 24 把之后才好的并成一行
ai_coc watch --upgrades --lead 5 --refill 60 --tower --helpers --stars   # 睡到这几个 (或 --next) 里最早的那个时间才结束，期间在 state.json 记下是谁在盯升级；放到后台跑
ai_coc note add "..." --seen 3fa2 --day   # 在 state.json 记下用户对一个世界的一条交代；`note` 连同交代版本列出来，`note done 1 --seen 3fa2 --day` 删掉一条；没带现在的版本就什么都不改
ai_coc donate                         # 部落里有人要兵就捐
ai_coc donate --dry-run               # 走完整个流程但停在真的捐出去之前
```

### 把游戏弄起来

其他每个指令都假设游戏已经在跑, 没开的话它们自己会开。它们处理不了的是「开着但不理人」的模拟器或游戏, 那是这几个的用途:

```bash
ai_coc launch                         # 模拟器没开就开, 然后把游戏叫起来
ai_coc launch --restart game          # 只重开游戏, 模拟器不动
ai_coc launch --restart emulator      # 连模拟器一起重开, 再把游戏叫起来
```

### 看它看到了什么

```bash
ai_coc capture --count 30             # 从活着的游戏连续抓画面,存进这次运行自己的文件夹
ai_coc <任何命令> --label baseline    # 给这次的文件夹取名字,之后找得回来
ai_coc <任何命令> --agent codex --session <id> --mission "打资源"  # 谁叫的; agent 一律要带, 没带会在 log 留 warning
ai_coc read shot.png                  # 每个识别器从这张图读到什么
ai_coc detect --frame shot.png        # 用 coc-vision 的村庄检测器找出画面上的东西: 每个单位图标, 不论游戏画在哪里、多大 (战斗卡片列、军队编辑、已保存的军队、增援窗口、聊天请求), 日夜两个世界每栋建筑, 和地图上的标记 (帆船、钟楼): 打印每个都框起来的图 (frames/annotated.png), 接着一个一行, 由上到下、每排由左到右, 框 (画面像素)、中心、名称、种类、分数, 战斗卡片再加数量; --find <名称> 只留下那一样 (英文名不分大小写或中文名, 例如 Boat、帆船、Laboratory), 说有没有找到, 再加 --tap 就像 tap 一样点分数最高那个的中心 (这时会占模拟器), 保存点完的画面; 不给 --frame 就读现在的画面, 不占模拟器; --day / --night 只认那个世界的, 两个都不给时认画面看得出的那个世界 (村庄自己的按钮, 或日世界战斗的可掠夺资源面板), 看不出来就两个世界的都认, 像菜单画面. data/models/ (装成包的话是 ~/.ai_coc/models/) 里要有 village_v7.onnx 和 village_v7.labels.json
ai_coc draw shot.png                  # 在一张下兵前的战斗截图上画出一份战术每一步会点在哪里 (标第几步和第几秒), 加上对齐格线模型读到的不能下兵区域、用来指位置的九宫格 (只有日世界; 用格子写的战术改画在格线模型从这张图定的格线上); 打印图片路径, 接着是它从卡片列数到的军队、每一步和它读不到的东西. --plan <名称或 JSON> 选战术 (不给就是设置文件给那个村庄的那一份, 夜世界那一份加 --night), --against <战术> 标出另一份不一样的落点, --only plan|grid 只画其中一样, --only lattice 只画那份格线 (日世界 50 格地图、44 格可建区, 夜世界加 --night 是 34 格地图, 每 5 格标号), --camera DX DY 是战斗镜头已经被拖了多少; 改给 --run <标签> 就用那次 `attack` 最新一场下兵前留下的那张图和镜头拖了多少. 不碰游戏
ai_coc lattice <截图或文件夹>          # 在存下的战斗截图上量日世界村庄的格线, 文件夹往下每一层都读 (`battle_screens` 或某一天的文件夹), `worlds.tsv` 记成夜世界的跳过: 先打印每种结果各几张, 再每张一行: 格距、第 0 条线怎么定的、50 格地图和 44 格可建区的四角、红线段离格线多近, 或量不出来的原因; 每个数字都在 `result.json`. --draw 把每张量出的格线画好存进这次记录文件夹的 frames/. 不碰游戏
ai_coc decision --prompt "<是非题>" --image-path shot.png  # 拿一张图问 Gemini Decisions API 一个是非题: 打印 yes 或 no 和那次调用花了几秒; 模型和密钥设在设置文件的 `gemini.decision`; --ground-truth yes|no 把你自己的答案记在旁边; 不碰游戏, 独立一个、试用中, 没有任何流程用它
ai_coc export                         # 从游戏里取出整个村庄,对照过名称,吐 JSON
ai_coc export --table                 # 同一份东西,画成表格给人看
ai_coc export --last                  # 直接读上一次的结果,完全不碰游戏
ai_coc growth                         # 比对存下的最旧跟最新两份导出,列出两个世界升了什么;--start-date / --end-date 缩小范围
ai_coc turnaround                     # 从运行记录算每次升级从到点到按下确认花了几秒,按王、实验室、建筑、战宠分;--since 指定起算时间 (ISO)
ai_coc farmed --by <session> --since <时间>  # 从运行记录把一个 session 每一次打资源加起来, 每个世界一段, 主村附星数; 不碰游戏
ai_coc tended --by <session> --since <时间>  # 从运行记录列出一个 session 升了什么、各花多少, 开了几次钟塔, 派了几次助手, 探矿者换了几次, 被抢登几次; 不碰游戏
ai_coc gamedata                       # 从模拟器上的游戏文件读出游戏自己的表(中英文名称、最高等级、每级的要求、标价和时间),每个游戏版本读一次,存在 data/game_data/<版本>/ (装成包的话是 ~/.ai_coc/game_data/<版本>/);--refresh 重新读
ai_coc search "Electro Dragon"        # 按 data_id 或中英文名称的一段查那份表 (没有名字含这一段的就列名字最接近的几种, 并标明不是符合的),村庄里有的再列出等级、升级中几点好、下一级的标价和升到满级或上限总共要多少多久 (有最近实付的折数就附估计),没有的兵种和法术列出解锁要什么;--rows 每一行分开列;不碰游戏
ai_coc search --section builder --day --skip-max-lvl  # 按分类列村庄里有的 (builder、lab、pets、equipment、helpers, 或 all), 两个世界各一段, 现在能升的按标价时间由短到长排前面; --day / --night 只留一个世界, --skip-max-lvl 不列满级的, 再给名称就在里面找
ai_coc view --zoom out                # 把镜头拉回所有坐标当初测量的那个视野
ai_coc world                          # 现在在日世界还是夜世界
ai_coc world --day                    # 坐船到日世界, 夜世界是 --night; 已经在那边就什么都不做
ai_coc attack                         # 打游戏当下所在的那个村庄, 打完印这一趟的进账; --json 印每一轮
```

游戏有两个村庄,日世界 (主村) 跟夜世界 (建筑大师基地),而它会开在上次离开的那一个,所以任何预设站在主村上的指令之前都值得先问一次 `world`。读它只花一张截图,不点任何东西也不动镜头。**没有指令会自己坐船**: 换村庄只有 `world --day` 跟 `world --night`,而在当下的村庄没事可做的指令 (例如在夜世界跑 `donate`) 会直接说明,游戏留在原地。

`read` 是回答「是识别错了, 还是那一下没点到」最快的方法: 它把一张图丢给每个识别器, 打印出战利品面板、仓库、卡片行、工人计数各自读到什么。

### 这次运行看到的东西放在哪

每一次运行都有自己的目录:

```
~/.ai_coc/logs/2026-08-29-011423-attack/
├── run.log        # 这一次的记录, 不掺别的
├── result.json    # 这个命令回答了什么
└── frames/        # 开 --debug 时是读过的每一张; 没开只有指令自己会留的那几张
```

目录在哪, 开跑第一行就会说, 而名字是「时间-命令」, 所以整个列出来就是一份历史。任何命令都可以加 `--label` 再接一段上去 (`2026-08-29-011423-attack-baseline`), 那是给之后要找回来的那一次用的。`~/.ai_coc/runs.jsonl` 把每一次运行的重点各记一行 (开始和结束、每一轮进攻和它用的战术、模拟器换手、每一个警告), 它不在 `logs/` 底下, 那个文件夹清掉了它还在, 每一份报告 (`turnaround`、`farmed`、`tended`、`status`) 也都读它而不读 log; 清掉 `logs/` 少的是截图和完整的 log, 还有 `turnaround` 算不到 2026-11-13 以前的购买; 要在完整的 log 里跨好几次找模式就 `grep -r ~/.ai_coc/logs/*/run.log`, 而且它会告诉你每一笔是哪一次跑出来的。

**画面留七天, log 永久留。** 一次运行的 `frames/` 过了七天就会被删掉, 同个目录里其他东西一律不动。这个差别值得讲清楚, 因为它非常不对称: 这台机器上 11 456 张画面加起来 27.2 GB, 而那些目录里其他的东西加起来只有 4.6 MB。要留久一点的东西自己复制出来。

## ⚙️ 设置

项目里不进 git 的 `data/config.json` (每个 worktree 读的都是主 checkout 的那份; 装成包、没有 checkout 的话放在 `~/.ai_coc/`) 放的是每个命令都会读的设置:

```json
{
  "thresholds": {
    "min_gold": 500000,
    "min_elixir": 500000,
    "min_dark": 5000
  },
  "stop_at": 90,
  "plans": {
    "day": "day_flat.json",
    "night": "night_flat.json"
  },
  "battle_screens": null,
  "adb_serial": "127.0.0.1:16384",
  "gemini": {
    "main": {
      "model": "gemini-4-argon",
      "base_url": "",
      "api_key": "",
      "thinking_level": "low"
    }
  }
}
```

这就是整份文件。**找不到文件的那次执行只会为了记下 `adb_serial` 建一份** —— 其他时候直接用上面这些值, 不动硬盘 —— 所以它是第一次有指令挑好模拟器的时候才出现的。存在之后每次加载都会被校正一次: 程序不再读的键会被删掉, 文件里没有的键会被补上, 所以硬盘上那份永远是「下一次跑会怎么跑」而不是「某一次存过什么」。

- **thresholds**: 谁值得打。订太高的话一轮会跳过几十个对手还开不了打。已经满过 `stop_at` 的仓库不列入, 循环已经把它当成满了
- **stop_at**: 每一种资源都满到几 % 就收工。**主村跟夜世界共用这一个数字**, 因为仓库的容量是循环自己去游戏里读的 —— 点一下储量条, 游戏就把 最大储存量 写在旁边。要**每一项**都满了才停, 不是任何一项到顶就走 —— 一场仗带回来三种资源, 一个仓库到顶不足以放弃另外两种还在赚的。夜世界的圣水车也算一个: 圣水仓库满了之后, 每一场的防守奖励还会存进车子里, 所以那边要连车子也满到同一个 % 才收工, 车子的上限写在它自己的面板上。`0` 代表永远不收工, 容量读不到的那一项也不列入计算。`--stop-at` 只盖过这一次, 给 `0` 也可以, 那是拿一个刚被打满的村庄测一场战斗时要用的
- **plans**: 每个村庄用哪一份战术打, `day` 是主村, `night` 是夜世界。值可以是 `src/ai_coc/plans/` 里一份计划文件的名字 (`dragon_balloon_top_right.json`, 有没有 `.json` 都行), 也可以是你自己的计划 JSON 的路径, 或是 `ai` (每一场问 Gemini)。换战术就是改这个值: `--plan` 只在那一次覆盖它, 给了写给另一个村庄的计划会报错。设置文件没有这一段就是主村打 `day_flat.json`、夜世界打 `night_flat.json`; 设成 `ai` 的村庄在 Gemini 答不出来时改打那一份
- **battle_screens**: `attack` 把每场下兵前的画面存到哪个文件夹底下, 给检测模型的 dataset 用, 每天一个 `<YYYYMMDD>_attack_farming` 文件夹。默认 `null` 就是不存, `attack --screens` 只在那一次覆盖它
- **adb_serial**: 要驱动哪一台模拟器, 写 `adb devices` 列出来的那个名字 (`127.0.0.1:16384`、`127.0.0.1:5555`, 或者 `emulator-5554`, 它跟 `127.0.0.1:5555` 是同一台雷电)。留空的话第一次运行会挑正在跑游戏的那一台, 两边都有就用 MuMu, 然后把它的名字写回这里。写了一个没有模拟器认得的名字会直接报错, 不会去猜
- **gemini**: 哪个模型接哪一种调用。`main` 一整趟只问一次, 而且问的是一整张截图 —— 两个世界的进攻计划 —— 没有在跟谁抢时间, 所以就用比较好的那个。`base_url` 留空就是 Google 官方端点。每个模型各带自己的 `api_key`, 所以接到代理服务器的那个可以放代理的密钥。它以明文存放, 空着的时候改用环境变量或 `.env` 里的 `GEMINI_API_KEY`

大招与法术的秒数不在这里了。以前它是一张按英雄写死的表, 而要填那张表, 就得在没看过村庄的情况下猜军队要走多久 —— 那是规划那一步的事, 而它是看着村庄做的。现在每一个时钟都写在计划里: 形状看 `plans/dragon_balloon_top_right.json`, 要重播一份就用 `--plan`。

其他东西都放在 `~/.ai_coc`: `ai_coc export` 跟 `ai_coc status` 存下的账号 JSON (一天一份)、每次运行的 log, 还有 `state.json` —— 现在是哪个命令在驱动模拟器、它的 pid、log 目录, 还有是谁开的 (`--agent`、`--session`、`--mission`)。跑完之后不会删掉, 所以那份记录说的是上一次跑的是什么, 而不是变成空的。它也是一把锁: 要操作模拟器的命令会先请占着的那次运行收工, 等它退出; 那次运行的程序已经不在的话就直接接手。带 `--yield` 开的是后台工作: 它不会停掉别人, 别人要用模拟器时它是被借走而不是被停掉, `ai_coc giveback` 还回来 (或借用的那一边最后一个命令跑完半小时) 之后, 它的 agent 会把它开回去。带 `--session` 的命令还会替那个 session 保留模拟器, 跑的时候跟跑完后两分钟, 别的 session 的命令插不进它两个命令之间: 会返回 `held` (或最多等 `--queue` 秒), 而 `tap`、`swipe`、`confirm` 和 `detect --tap` 只在自己 session 的保留里才按。`ai_coc hold` 只拿保留不做事, `ai_coc giveback` 放掉, `ai_coc stop` 取消。文件还有另一块 `watch`: agent 等升级时睡在上面的 `ai_coc watch` 进程, 有自己的 pid, 所以有没有人在盯, 看那个进程还在不在。新开的 watch 会先停掉还活着的那一个再接手, `ai_coc stop` 也停得到它。第三块 `notes` 放用户对两个世界各自的交代, 用 `ai_coc note` 维护。每次写入也会在 `~/.ai_coc/backups/` 留一份, 只留最新的 20 份; 文件读不到时会接着最新那份备份写, 不会覆盖成空的。

## 🤝 参与贡献

开发环境、架构、打包发布跟 CI 的说明都在 [CONTRIBUTING.md](https://github.com/Mai0313/ai_coc/blob/main/.github/CONTRIBUTING.md)。

## ⚠️ 免责声明

本项目与 Supercell 没有任何关系, 也没有得到 Supercell 的认可或赞助。《部落冲突》(Clash of Clans) 是 Supercell 的商标, 游戏的名称与美术素材都属于 Supercell。

Supercell 的服务条款禁止使用自动化软件、模拟器和机器人, 并允许 Supercell 封禁或删除使用这些工具的账号。运行这个工具, 就是让它操作的账号承担这个风险, 请自行斟酌使用。

## 📄 许可

MIT, 见 `LICENSE`。
