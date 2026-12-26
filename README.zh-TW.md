<div align="center" markdown="1">

# AI CoC

[![PyPI version](https://img.shields.io/pypi/v/ai_coc.svg)](https://pypi.org/project/ai_coc/) [![python](https://img.shields.io/badge/-Python_%7C_3.12%7C_3.13%7C_3.14-blue?logo=python&logoColor=white)](https://www.python.org/downloads/source/) [![uv](https://img.shields.io/badge/-uv_dependency_management-2C5F2D?logo=python&logoColor=white)](https://docs.astral.sh/uv/) [![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff) [![ty](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ty/main/assets/badge/v0.json)](https://github.com/astral-sh/ty) [![Pydantic v2](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/pydantic/pydantic/main/docs/badge/v2.json)](https://docs.pydantic.dev/latest/contributing/#badges) [![tests](https://github.com/Mai0313/ai_coc/actions/workflows/test.yml/badge.svg)](https://github.com/Mai0313/ai_coc/actions/workflows/test.yml) [![code-quality](https://github.com/Mai0313/ai_coc/actions/workflows/code-quality-check.yml/badge.svg)](https://github.com/Mai0313/ai_coc/actions/workflows/code-quality-check.yml) [![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/Mai0313/ai_coc) [![license](https://img.shields.io/badge/License-MIT-green.svg?labelColor=gray)](https://github.com/Mai0313/ai_coc/tree/main?tab=License-1-ov-file) [![PRs](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](https://github.com/Mai0313/ai_coc/pulls) [![contributors](https://img.shields.io/github/contributors/Mai0313/ai_coc.svg)](https://github.com/Mai0313/ai_coc/graphs/contributors)

</div>

一個 Windows 命令列工具, 用來玩跑在 MuMu 模擬器 12 或雷電模擬器 14 裡的《部落衝突》。畫面判讀是它自己做的, 讀到什麼就轉成 ADB 點擊, 並在下一張截圖上確認結果。Gemini 每一場只被問一個問題: 這個村莊該怎麼打。

其他語言版本：[English](README.md) | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md)

## ✨ 功能

**自己打資源。** 搜尋對手, 跳過戰利品不到門檻的, 十秒左右把整支軍隊放下去, 打完回營再來下一場, 倉庫滿了自己停。畫面判讀是在本機做的而不是送出去問: 戰利品面板、兵力條、卡片列全部靠模板比對, 所以跳過一個對手不花錢, 一場戰鬥也不會卡在網路上。

**照寫好的計畫打, 你要它問才問 Gemini。** 每個村莊用 `plans` 設定指到的那一份計畫 (一個看得懂、改得動的計畫檔), 畫面判讀、軍隊跟下兵都在本機做。把某個村莊設成 `ai`, 它才改成每一場問 Gemini 一個問題, 而且是在對手已經通過門檻之後才問: 這個村莊該怎麼打。它回答投兵線的兩端、每瓶狂暴跟冰凍的落點, 還有每張英雄卡是誰。沒有 API key 的話那個村莊改打它寫好的計畫, 其他功能照常。

**把打到的花掉。** 建築、英雄、研究、寵物跟城牆由 agent 透過建造面板升級, 用的是 `tap`、`swipe` 跟 `confirm`。城牆付錢的當下就升級完成, 不佔工人也不跑計時器, 所以倉庫滿了就是它的出口。

**顧著村莊不停擺。** 收採集器、讀每個工人在蓋什麼還剩多久、有人在部落聊天室要兵就捐給他。

**自己爬得回來。** 掛太久被踢掉的連線會自動重開遊戲繼續跑, 不管當下在跑哪個迴圈。伺服器沒回應的時候會等它回來, 而不是一直對著載入畫面亂點。

從遊戲取出的村莊 JSON 會保留看不懂的欄位跟 `data_id` 而不是直接失敗, 段落也是讀出來的而不是寫死一份清單。

## 📋 環境需求

- Windows。程式要呼叫 `mumu-cli.exe` 或 `ldconsole.exe`、用 `winreg` 讀登錄檔、用 `ctypes.windll` 讀寫剪貼簿, 這些在別的系統上都不存在
- [MuMu 模擬器 12](https://www.mumuplayer.com/) 或 [雷電模擬器 14](https://www.ldplayer.tw/), 裝好部落衝突, 解析度 1600x900。雷電要在設定裡打開 ADB 偵錯 (本地連接)
- 一把 Gemini API key, 存在下面那份設定檔的 `gemini.main.api_key`。它只回答一件事: 每場的戰術。沒有它的話進攻迴圈會退回固定戰術, 其他指令本來就不會問它任何事

## 🚀 安裝與執行

從 PyPI 執行, 不留任何東西在系統上:

```bash
uvx ai_coc --help
```

或者正常安裝:

```bash
uv tool install ai_coc
ai_coc --help
```

每個 [release](https://github.com/Mai0313/ai_coc/releases) 都附了編譯好的 Windows 執行檔。

## 🎮 從終端機玩

每一件事都是一個 sub-command; `ai_coc --help` 會列出全部。

### 打資源

```bash
ai_coc attack                    # 打一場
ai_coc attack --repeat 5         # 連打五場
ai_coc attack --repeat 0         # 一直打到某個倉庫滿為止
ai_coc stop                      # 打完當下這一場就收工
ai_coc giveback                  # 放掉這個 session 的保留, 把借來的模擬器還回去
ai_coc attack --stop-at 0        # 不管倉庫多滿都照打
ai_coc attack --repeat 0 --until-idle  # 這個村莊有工人或實驗室閒著也收工
ai_coc attack --repeat 0 --until-idle builder  # 只看工人 (`lab` 只看實驗室)
ai_coc attack --until-stars 15 --stop-at 0  # 打日世界, 結算畫面讀到的星數加起來到 15 就收工
ai_coc attack --until-stars 15 --since <時間> --stop-at 0  # 那個時間起開跑的日世界進攻讀到的星數也算, 中斷後同一行開回去只打剩下的
```

`stop` 在 `~/.ai_coc/state.json` 上做個記號就回來。迴圈在回合之間跟對手之間讀它, 絕不會在戰鬥中途停, 所以最壞是多打一場: 打到一半棄權會把軍隊丟在場上, 遊戲停在下一輪回不了家的畫面。盯升級的也一起停; `ai_coc stop emulator` 或 `ai_coc stop watch` 只停其中一個。沒有東西在跑的時候它會直接說沒有, 而不是留一個沒人會收的請求。

戰利品門檻讀設定檔, 也可以只蓋過這一次。**不給旗標跟給 `0` 是兩件事**: 不給是沿用設定檔的值, `0` 才是把那條門檻整個拿掉:

```bash
ai_coc attack --min-gold 800000
ai_coc attack --min-gold 0 --min-elixir 0 --min-dark 0    # 打第一個看到的對手
```

每個會看畫面的指令都可以把它看過的畫面全部留下來, 那是事後跟這場吵架的依據:

```bash
ai_coc attack --debug                # 迴圈自己讀的每一張, 檔名就是它當下在問什麼, log 也記到 DEBUG
ai_coc attack --debug --shot-every 4 # 另外每四秒再存一張
```

戰術是一份檔案而不是寫死的常數, 所以打得好的那場可以重來, 打得爛的那場可以改。重播的時候完全不會呼叫 Gemini:

```bash
ai_coc attack --plan-out used.json    # 把這一場實際用的計畫存下來
ai_coc attack --plan used.json     # 照那份再打一次, 改過的也算
ai_coc attack --plan ai            # 不管 `plans` 怎麼設, 這次每場問 Gemini
```

### 收訓練資料

```bash
ai_coc attack --repeat 0 --screens D:/dataset/screens              # 日夜兩個世界: 這一趟的下兵前開局畫面改存進這個資料夾, 不存到設定檔 `battle_screens` 的那一個
ai_coc dataset scout --dir D:/dataset/scout --count 200            # 只在日世界: 每個對手的偵察畫面存一張到自己的資料夾 (哪個磁碟都行) 就按下一個, 一場都不打
ai_coc dataset scout --dir D:/dataset/scout --count 200 --keep-gold 2000000  # 同上; 再搜一次金幣會低於 200 萬就先停
ai_coc dataset icons --dir D:/dataset/icons                        # 從遊戲自己的檔案切出日夜兩個世界每張戰鬥卡片的圖
ai_coc dataset buildings --dir D:/dataset/buildings                # 從遊戲自己的檔案切出日夜兩個世界每棟建築在地圖上的樣子, 每一級的每種外觀
ai_coc dataset bubbles --dir D:/dataset/bubbles                    # 從遊戲自己的檔案切出建築頭上的採集器與提示氣泡圖
```

設定檔的 `battle_screens` 設了資料夾, 每一次 `attack` 就替偵測模型的 dataset 存這些畫面, 搭在正常打資源上, 日夜兩個世界都能用, 不多拍截圖、不多花金幣或時間, 也跟 `--debug` 和 `--shot-every` 獨立。每場下兵前鏡頭拉遠後的畫面 (日世界以及夜世界第一、二階段) 會存成 1600x900 無損 `<執行目錄>-0001.png` 放進 `<battle_screens>/<YYYYMMDD>_attack_farming/` (開跑那天的日期; 帶 `--screens` 的那一趟改放它給的資料夾), 不會覆蓋既有檔案, 同時維護同層的 `worlds.tsv` (`<stem>\t<day|night>`) 讓兩個世界共用同一個資料夾, 每張記進 `~/.ai_coc/runs.jsonl`, 結束時印出張數摘要; 寫檔失敗只記 warning, 不中斷打資源。

`dataset scout` 每張都是完整的 1600x900 偵察畫面, 無損, 等戰利品面板畫完才拍, 存成 `<執行目錄>-0001.png` 一路編號放進 `--dir` (一定要給)。每張在 `~/.ai_coc/runs.jsonl` 也有一行, 寫著路徑跟對手的戰利品。每按一次下一個都要付一次金幣搜尋費, `--keep-gold` 是這一趟守住的底線。偵察倒數萬一跑完, 開打的那一場不出兵, 等它打完再回營。加 `--yield` 就跟打資源一樣是可以借走的背景工作。

`dataset icons` 不碰畫面: 它從模擬器讀遊戲自己的圖檔跟貼圖, 把戰鬥卡片上的每張圖照遊戲原本的大小畫在透明背景上, 日夜兩個世界都有: 部隊跟小隊、超級兵種、法術、攻城機器、英雄跟它的技能圖、活動兵種。圖放進 `--dir` (一定要給) 底下以遊戲版本命名的資料夾, 照世界跟種類分開, 檔名是英文, 附一份 `manifest.json`, 照遊戲的表寫上每張的英文、中文名稱跟 data id, 還有一張把所有圖排在一起的 `overview.png`。遊戲更新後跑一次; 同一個版本再跑會把那個資料夾整個換掉。

`dataset buildings` 對村莊地圖做同樣的事: 每棟建築照地圖上的樣子、照遊戲原本的比例畫在透明背景上, 日夜兩個世界都有。看起來一樣的等級併成一類, 用它涵蓋的等級命名 (`Cannon_7-8`), 每一類畫出遊戲給它的每種樣子: 砲塔 16 個方向、金礦或倉庫空的、半滿、滿的, 有第二種模式的防禦也畫那種模式。城牆 (每一級的每個零件)、陷阱、障礙物、裝飾跟免費場景的村莊地面也一起切出來, 標上種類, 當合成畫面的雜物跟背景。圖放進 `--dir` (一定要給) 底下以遊戲版本命名的資料夾, 照世界、種類、建築分開, 附一份 `manifest.json`, 寫上每張圖的名稱、data id、類別、涵蓋的等級、哪種樣子、佔幾格、錨點 (佔地最後方那個角在圖裡的像素, 放到地圖格子上用的), 以及一格是幾個檔案單位, 還有一張每類一張圖的 `overview.png`。不碰畫面。

`dataset bubbles` 從 `sc/ui.sc`、`sc/ui_bb2.sc` 與 `sc/medal_event_supertroop.sc` 切出 45 張組裝好的建築頭上氣泡圖, 分六類 (`collector` 採集器、`marker` 標記、`notice` 提示、`event` 活動、`bar` 進度條、`text_bubble` 文字氣泡: 日夜兩個世界一般與滿倉資源、寶庫滿、幫手就緒、鐘塔加速、被攻擊的聖水車、帆船標記、通用提示、活動徽章、進度條與文字氣泡), 存進 `<--dir>/<遊戲版本>/`, 附 `manifest.json` 與 `overview.png`。不碰畫面。這些資料夾都不會被清掉。

### 把打到的花掉

```bash
ai_coc confirm --price 10800                 # 確認視窗要的價格剛好是這個才按確認
ai_coc confirm --price 1600000 --pay gold    # 從面板選起來的那面牆, 用金幣付
ai_coc confirm --price 10800 --item "加農炮 12 級"  # 一樣, 再把買的是什麼記進紀錄給 tended 列
ai_coc listprice --day                      # 面板要的價格跟 search 的牌價一樣了: status 不再照之前的折扣估
ai_coc helper send apprentice 神盾勇者 --recurring  # 派建築工人學徒 (assistant 是實驗助手) 去幫日世界那件正在升的; --recurring 勾「將被指派直到升級完成」, 冷卻完自己回去; 不花資源
ai_coc helper cancel apprentice              # 停掉它的連續指派: 正在做的這一小時照做完, 冷卻完不再回去
ai_coc prospector                           # 從建造面板的英雄裝備分頁讀三種礦石跟各自的上限; 不換
ai_coc prospector starry glowy              # 探礦者有空時把星礦換成紫礦 (shiny 藍、glowy 紫、starry 星), 滑桿停在上限
```

升級都走建造面板, 城牆也是: `tap` 跟 `swipe` 負責點跟捲, 並留下按完的畫面; `confirm` 是唯一會花錢的那一下, 只有確認視窗要的價格跟給的一樣、而且是金幣聖水黑水才按。加 `--pay` 時從面板點出來的城牆選單開始: 那顆升級鈕要的價格跟給的一樣、而且買得起才按, 再按它跳出來的確認視窗或批次的對話框。

### 顧著村莊

```bash
ai_coc collect                        # 把有東西的採集器全部收掉
ai_coc status                         # 兩個世界的升級實際幾點好（藥水算進去），加上這個世界的倉庫、寶石、護盾跟每日星星，每個世界印成一張表，每件附下一級要多少、要多久（照那個世界一天內最近一次實付的折數估），三小時內到點的都續升而倉庫付不完的每一項另印一行，還有還在跑的藥水，跟每個世界用 `note` 記下的交代；--json 印欄位
ai_coc status --last                  # 不碰遊戲，從存下的最新匯出印同樣的表；--within 24 把之後才好的併成一行
ai_coc watch --upgrades --lead 5 --refill 60 --tower --helpers --stars   # 睡到這幾個 (或 --next) 裡最早的那個時間才結束，期間在 state.json 記下是誰在盯升級；丟到背景跑
ai_coc note add "..." --seen 3fa2 --day   # 在 state.json 記下使用者對一個世界的一條交代；`note` 連同交代版本列出來，`note done 1 --seen 3fa2 --day` 刪掉一條；沒帶現在的版本就什麼都不改
ai_coc donate                         # 部落裡有人要兵就捐
ai_coc donate --dry-run               # 走完整個流程但停在真的捐出去之前
```

### 把遊戲弄起來

其他每個指令都假設遊戲已經在跑, 沒開的話它們自己會開。它們處理不了的是「開著但不理人」的模擬器或遊戲, 那是這幾個的用途:

```bash
ai_coc launch                         # 模擬器沒開就開, 然後把遊戲叫起來
ai_coc launch --restart game          # 只重開遊戲, 模擬器不動
ai_coc launch --restart emulator      # 連模擬器一起重開, 再把遊戲叫起來
```

### 看它看到了什麼

```bash
ai_coc capture --count 30             # 從活著的遊戲連續抓畫面,存進這次執行自己的資料夾
ai_coc <任何指令> --label baseline    # 給這次的資料夾取名字,之後找得回來
ai_coc <任何指令> --agent codex --session <id> --mission "打資源"  # 誰叫的; agent 一律要帶, 沒帶會在 log 留 warning
ai_coc read shot.png                  # 每個判讀器從這張圖讀到什麼
ai_coc detect --frame shot.png        # 用 coc-vision 的村莊偵測器找出畫面上的東西: 每個單位圖示, 不論遊戲畫在哪裡、多大 (戰鬥卡片列、軍隊編輯、已儲存的軍隊、增援視窗、聊天請求), 日夜兩個世界每棟建築, 跟地圖上的標記 (帆船、鐘樓): 印出每個都框起來的圖 (frames/annotated.png), 接著一個一行, 由上到下、每排由左到右, 框 (畫面像素)、中心、名稱、種類、分數, 戰鬥卡片再加數量; --find <名稱> 只留下那一樣 (英文名不分大小寫或中文名, 例如 Boat、帆船、Laboratory), 說有沒有找到, 再加 --tap 就像 tap 一樣點分數最高那個的中心 (這時會佔模擬器), 存下點完的畫面; 不給 --frame 就讀現在的畫面, 不佔模擬器; --day / --night 只認那個世界的, 兩個都不給時認畫面看得出的那個世界 (村莊自己的按鈕, 或日世界戰鬥的可掠奪資源面板), 看不出來就兩個世界的都認, 像選單畫面. data/models/ (裝成套件的話是 ~/.ai_coc/models/) 裡要有 village_v7.onnx 跟 village_v7.labels.json
ai_coc draw shot.png                  # 在一張下兵前的戰鬥截圖上畫出一份戰術每一步會點在哪裡 (標第幾步跟第幾秒), 加上對齊格線模型讀到的不能下兵區域、拿來指位置的九宮格 (只有日世界; 用格子寫的戰術改畫在格線模型從這張圖定的格線上); 印出圖檔路徑, 接著是它從卡片列數到的軍隊、每一步跟它讀不到的東西. --plan <名稱或 JSON> 選戰術 (不給就是設定檔給那個村莊的那一份, 夜世界那一份加 --night), --against <戰術> 標出另一份不一樣的落點, --only plan|grid 只畫其中一樣, --only lattice 只畫那份格線 (日世界 50 格地圖、44 格可建區, 夜世界加 --night 是 34 格地圖, 每 5 格標號), --camera DX DY 是戰鬥鏡頭已經被拖了多少; 改給 --run <標籤> 就用那次 `attack` 最新一場下兵前留下的那張圖跟鏡頭拖了多少. 不碰遊戲
ai_coc lattice <截圖或資料夾>          # 在存下的戰鬥截圖上量日世界村莊的格線, 資料夾往下每一層都讀 (`battle_screens` 或某一天的資料夾), `worlds.tsv` 記成夜世界的跳過: 先印每種結果各幾張, 再每張一行: 格距、第 0 條線怎麼定的、50 格地圖跟 44 格可建區的四角、紅線段離格線多近, 或量不出來的原因; 每個數字都在 `result.json`. --draw 把每張量出的格線畫好存進這次紀錄資料夾的 frames/. 不碰遊戲
ai_coc decision --prompt "<是非題>" --image-path shot.png  # 拿一張圖問 Gemini Decisions API 一個是非題: 印 yes 或 no 跟那次呼叫花了幾秒; 模型跟金鑰設在設定檔的 `gemini.decision`; --ground-truth yes|no 把你自己的答案記在旁邊; 不碰遊戲, 獨立一支、試用中, 沒有任何流程用它
ai_coc export                         # 從遊戲裡取出整個村莊,對照過名稱,吐 JSON
ai_coc export --table                 # 同一份東西,畫成表格給人看
ai_coc export --last                  # 直接讀上一次的結果,完全不碰遊戲
ai_coc growth                         # 比對存下的最舊跟最新兩份匯出,列出兩個世界升了什麼;--start-date / --end-date 縮小範圍
ai_coc turnaround                     # 從打資源紀錄算每次升級從到點到按下確認花了幾秒,依王、實驗室、建築、戰寵分;--since 指定起算時間 (ISO)
ai_coc farmed --by <session> --since <時間>  # 從執行紀錄把一個 session 每一次打資源加起來, 每個世界一段, 日世界附星數; 不碰遊戲
ai_coc tended --by <session> --since <時間>  # 從執行紀錄列出一個 session 升了什麼、各花多少, 開了幾次鐘塔, 派了幾次助手, 探礦者換了幾次, 被搶登幾次; 不碰遊戲
ai_coc gamedata                       # 從模擬器上的遊戲檔讀出遊戲自己的表(中英文名稱、最高等級、每級的要求、牌價和時間),每個遊戲版本讀一次,存在 data/game_data/<版本>/ (裝成套件的話是 ~/.ai_coc/game_data/<版本>/);--refresh 重新讀
ai_coc search "Electro Dragon"        # 照 data_id 或中英文名稱的一段查那份表 (沒有名字含這一段的就列名字最接近的幾種, 並標明不是符合的),村莊裡有的再列出等級、升級中幾點好、下一級的牌價跟升到滿級或上限總共要多少多久 (有最近實付的折數就附估計),沒有的兵種跟法術列出解鎖要什麼;--rows 每一列分開列;不碰遊戲
ai_coc search --section builder --day --skip-max-lvl  # 照分類列村莊裡有的 (builder、lab、pets、equipment、helpers, 或 all), 兩個世界各一段, 現在能升的照牌價時間由短到長排前面; --day / --night 只留一個世界, --skip-max-lvl 不列滿級的, 再給名稱就在裡面找
ai_coc view --zoom out                # 把鏡頭拉回所有座標當初量測的那個視野
ai_coc world                          # 現在在日世界還是夜世界
ai_coc world --day                    # 坐船到日世界, 夜世界是 --night; 已經在那邊就什麼都不做
ai_coc attack                         # 打遊戲當下所在的那個村莊, 打完印這一趟的進帳; --json 印每一輪
```

遊戲有兩個村莊,日世界 (主村) 跟夜世界 (建築大師基地),而它會開在上次離開的那一個,所以任何預設站在主村上的指令之前都值得先問一次 `world`。讀它只花一張截圖,不點任何東西也不動鏡頭。**沒有指令會自己坐船**: 換村莊只有 `world --day` 跟 `world --night`,而在當下的村莊沒事可做的指令 (例如在夜世界跑 `donate`) 會直接說明,遊戲留在原地。

`read` 是回答「是判讀錯了, 還是那一下沒點到」最快的方法: 它把一張圖丟給每個判讀器, 印出戰利品面板、倉庫、卡片列、工人計數各自讀到什麼。

### 這次執行看到的東西放在哪

每一次執行都有自己的目錄:

```
~/.ai_coc/logs/2026-08-29-011423-attack/
├── run.log        # 這一次的紀錄, 不摻別的
├── result.json    # 這個指令回答了什麼
└── frames/        # 開 --debug 時是讀過的每一張; 沒開只有指令自己會留的那幾張
```

目錄在哪, 開跑第一行就會說, 而名字是「時間-指令」, 所以整個列出來就是一份歷史。任何指令都可以加 `--label` 再接一段上去 (`2026-08-29-011423-attack-baseline`), 那是給之後要找回來的那一次用的。`~/.ai_coc/runs.jsonl` 把每一次執行的重點各記一行 (開始跟結束、每一輪進攻跟它用的戰術、模擬器換手、每一個警告), 它不在 `logs/` 底下, 那個資料夾清掉了它還在, 每一份報告 (`turnaround`、`farmed`、`tended`、`status`) 也都讀它而不讀 log; 清掉 `logs/` 少的是截圖跟完整的 log, 還有 `turnaround` 算不到 2026-11-13 以前的購買; 要在完整的 log 裡跨好幾次找模式就 `grep -r ~/.ai_coc/logs/*/run.log`, 而且它會告訴你每一筆是哪一次跑出來的。

**畫面留七天, log 永久留。** 一次執行的 `frames/` 過了七天就會被刪掉, 同個目錄裡其他東西一律不動。這個差別值得講清楚, 因為它非常不對稱: 這台機器上 11 456 張畫面加起來 27.2 GB, 而那些目錄裡其他的東西加起來只有 4.6 MB。要留久一點的東西自己複製出來。

## ⚙️ 設定

專案裡不進 git 的 `data/config.json` (每個 worktree 讀的都是主 checkout 的那份; 裝成套件、沒有 checkout 的話放在 `~/.ai_coc/`) 放的是每個指令都會讀的設定:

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

這就是整份檔案。**找不到檔案的那次執行只會為了記下 `adb_serial` 建一份** —— 其他時候直接用上面這些值, 不動硬碟 —— 所以它是第一次有指令挑好模擬器的時候才出現的。存在之後每次載入都會被校正一次: 程式不再讀的鍵會被刪掉, 檔案裡沒有的鍵會被補上, 所以硬碟上那份永遠是「下一次跑會怎麼跑」而不是「某一次存過什麼」。

- **thresholds**: 誰值得打。訂太高的話一輪會跳過幾十個對手還開不了打。已經滿過 `stop_at` 的倉庫不列入, 迴圈已經把它當成滿了
- **stop_at**: 每一種資源都滿到幾 % 就收工。**主村跟夜世界共用這一個數字**, 因為倉庫的容量是迴圈自己去遊戲裡讀的 —— 點一下儲量條, 遊戲就把 最大儲存量 寫在旁邊。要**每一項**都滿了才停, 不是任何一項到頂就走 —— 一場仗帶回來三種資源, 一個倉庫到頂不足以放棄另外兩種還在賺的。夜世界的聖水車也算一個: 聖水倉庫滿了之後, 每一場的防守獎勵還會存進車子裡, 所以那邊要連車子也滿到同一個 % 才收工, 車子的上限寫在它自己的面板上。`0` 代表永遠不收工, 容量讀不到的那一項也不列入計算。`--stop-at` 只蓋過這一次, 給 `0` 也可以, 那是拿一個剛被打滿的村莊測一場戰鬥時要用的
- **plans**: 每個村莊用哪一份戰術打, `day` 是主村, `night` 是夜世界。值可以是 `src/ai_coc/plans/` 裡一份計畫檔的名字 (`dragon_balloon_top_right.json`, 有沒有 `.json` 都行), 也可以是你自己的計畫 JSON 的路徑, 或是 `ai` (每一場問 Gemini)。換戰術就是改這個值: `--plan` 只在那一次覆蓋它, 給了寫給另一個村莊的計畫會報錯。設定檔沒有這一段就是主村打 `day_flat.json`、夜世界打 `night_flat.json`; 設成 `ai` 的村莊在 Gemini 答不出來時改打那一份
- **battle_screens**: `attack` 把每場下兵前的畫面存到哪個資料夾底下, 給偵測模型的 dataset 用, 每天一個 `<YYYYMMDD>_attack_farming` 資料夾。預設 `null` 就是不存, `attack --screens` 只在那一次覆蓋它
- **adb_serial**: 要驅動哪一台模擬器, 寫 `adb devices` 列出來的那個名字 (`127.0.0.1:16384`、`127.0.0.1:5555`, 或者 `emulator-5554`, 它跟 `127.0.0.1:5555` 是同一台雷電)。留空的話第一次執行會挑正在跑遊戲的那一台, 兩邊都有就用 MuMu, 然後把它的名字寫回這裡。寫了一個沒有模擬器認得的名字會直接報錯, 不會去猜
- **gemini**: 哪個模型接哪一種呼叫。`main` 一整趟只問一次, 而且問的是一整張截圖 —— 兩個世界的進攻計畫 —— 沒有在跟誰搶時間, 所以就用比較好的那個。`base_url` 留空就是 Google 官方端點。每個模型各帶自己的 `api_key`, 所以接到代理伺服器的那個可以放代理的金鑰。它以明文存放, 空著的時候改用環境變數或 `.env` 裡的 `GEMINI_API_KEY`

大招與法術的秒數不在這裡了。以前它是一張按英雄寫死的表, 而要填那張表, 就得在沒看過村莊的情況下猜軍隊要走多久 —— 那是規劃那一步的事, 而它是看著村莊做的。現在每一個時鐘都寫在計畫裡: 形狀看 `plans/dragon_balloon_top_right.json`, 要重播一份就用 `--plan`。

其他東西都放在 `~/.ai_coc`: `ai_coc export` 跟 `ai_coc status` 存下的帳號 JSON (一天一份)、每次執行的 log, 還有 `state.json` —— 現在是哪個指令在驅動模擬器、它的 pid、log 目錄, 還有是誰開的 (`--agent`、`--session`、`--mission`)。跑完之後不會刪掉, 所以那份記錄說的是上一次跑的是什麼, 而不是變成空的。它也是一把鎖: 要操作模擬器的指令會先請佔著的那次執行收工, 等它退出; 那次執行的程序已經不在的話就直接接手。帶 `--yield` 開的是背景工作: 它不會停掉別人, 別人要用模擬器時它是被借走而不是被停掉, `ai_coc giveback` 還回來 (或借用的那一邊最後一個指令跑完半小時) 之後, 它的 agent 會把它開回去。帶 `--session` 的指令還會替那個 session 保留模擬器, 跑的時候跟跑完後兩分鐘, 別的 session 的指令插不進它兩個指令之間: 會回 `held` (或最多等 `--queue` 秒), 而 `tap`、`swipe`、`confirm` 跟 `detect --tap` 只在自己 session 的保留裡才按。`ai_coc hold` 只拿保留不做事, `ai_coc giveback` 放掉, `ai_coc stop` 取消。檔案還有另一塊 `watch`: agent 等升級時睡在上面的 `ai_coc watch` 程序, 有自己的 pid, 所以有沒有人在盯, 看那個程序還在不在。新開的 watch 會先停掉還活著的那一個再接手, `ai_coc stop` 也停得到它。第三塊 `notes` 放使用者對兩個世界各自的交代, 用 `ai_coc note` 維護。每次寫入也會在 `~/.ai_coc/backups/` 留一份, 只留最新的 20 份; 檔案讀不到時會接著最新那份備份寫, 不會蓋成空的。

## 🤝 參與貢獻

開發環境、架構、打包發布跟 CI 的說明都在 [CONTRIBUTING.md](https://github.com/Mai0313/ai_coc/blob/main/.github/CONTRIBUTING.md)。

## ⚠️ 免責聲明

本專案與 Supercell 沒有任何關係, 也沒有得到 Supercell 的認可或贊助。《部落衝突》(Clash of Clans) 是 Supercell 的商標, 遊戲的名稱與美術素材都屬於 Supercell。

Supercell 的服務條款禁止使用自動化軟體、模擬器和機器人, 並允許 Supercell 停權或刪除使用這些工具的帳號。執行這個工具, 就是讓它操作的帳號承擔這個風險, 請自行斟酌使用。

## 📄 授權

MIT, 見 `LICENSE`。
