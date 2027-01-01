---
name: repair-emulator
description: >-
  模擬器本身壞了就來修: 雷電 (LDPlayer) 或 MuMu 閃退、視窗不見了、開不起來、一直開開關關、ADB 連不上, `ai_coc` 報「模擬器尚未開放 ADB 連接埠：127.0.0.1:0」, 解析度變成 1920x1080, 或者遊戲程序在卻沒出現在畫面上 (包括遊戲跳到 Google Play 要求先更新). 使用者說「模擬器閃退了」「雷電開不起來」「ADB 連不上」「launch 失敗」「模擬器怪怪的」的時候用這個 skill, takeover、watch-and-fix、upgrades 跑到一半因為模擬器掛掉而停下來的時候也用. 靠截圖跟模擬器自己的 CLI 分出是哪一種壞法, 弄回 `ai_coc launch` 站得上村莊的狀態, **不改程式碼**; 修不好, 或者要動模擬器設定畫面的, 停下來請人.
---

# 修模擬器

## 做完的樣子

一趟只有四種收尾, 回覆裡講是哪一種:

- **修好了**: 過了「修好的標準」
- **交給使用者**: 撞到「什麼時候請人」列的情況, 照那一節交代, 他說改好了你再照「修好的標準」驗
- **不是模擬器的事**: 模擬器好好的而 `ai_coc` 還是失敗, 那是程式的問題, 這裡不改, 交給 watch-and-fix
- **你是 subagent**: 不修, 看完就交回主 session (見「動手之前」)

下面的壞法全部是 2026-09-26 起在雷電 14 上實際看到的. MuMu 還沒走過一遍: 方法一樣 (先看, 再動手, 修不好請人), 但雷電的指令跟檔案不適用, 它的 CLI 看 `src/ai_coc/adapters/mumu.py`.

## 先看畫面, 不要從 log 猜

這是使用者明講的規矩. 那天一個 `launch` 失敗從 logcat 推了很久推不出來, 改成每秒截一張, 馬上看到遊戲啟動時會先跳回桌面一兩秒.

- **Android 裡的畫面**用這個 skill 的 `scripts/look.py`. `status`、`stock` 這種走 `commands._controller()` 的指令會先 `ensure_coc` 把模擬器跟遊戲開起來, 修的時候正好不能那樣; `ai_coc capture` 跟 upgrades 用的 `tap`、`swipe`、`confirm`、`boost` 走 `_attached`, 不開東西, 但模擬器沒開、還在開機 (port 0) 或遊戲不在任何 display 上, 它們都只會報錯, 不看 Android 的畫面

    ```bash
    uv run --no-sync python .agents/skills/repair-emulator/scripts/look.py <資料夾> 15 1
    ```

    開機跟遊戲啟動是一段過程, 一張看不出來, 要連拍. ADB 連不上它會直接報錯, 那句話本身就是答案

- **模擬器視窗本身** (雷電的錯誤框、它的修復工具) 在 Android 外面, 要截桌面, 那需要使用者授權. 沒授權就請他截圖或描述, 不要猜

- 看過的每一張都發給使用者

## 動手之前

- **你是 subagent 就不要修.** 這份 skill 要跟使用者講話、請他改設定, subagent 做不到. 停手, 把 `state.json`、`list2` 那一行跟截圖交回給主 session, 由它照這份處理. 交回的話用繁體中文寫, 標點用半形, 路徑跟指令照原樣: 英文的回報會讓主 session 回使用者的話也跟著變成英文
- **你的 shell 看不到雷電的視窗, 就一樣都不修, 停手請使用者來幫忙** (使用者 2026-12-01 定的). 有些環境把指令跑在另一個 Windows 桌面上, 從那裡 `ldconsole list2` 跟 `isrunning` 永遠說雷電關著, 每個 `ai_coc` 指令的 log 都印 `LDPlayer lists instance 0 as down, but its ADB answers`. 這是正常的, 遊戲走 ADB 照樣打得下去, 不用處理; 只是在那裡雷電開了沒、關掉了沒都讀不準, 所以重開、`ldconsole quit` / `launch`、`ai_coc launch --restart emulator` 都不做. 認法: `dnplayer.exe` 在, 你讀到的 `(Get-Process dnplayer).MainWindowHandle` 是 0, 而且 `list2` 跟 `isrunning` 說雷電關著; `list2` 說在跑、第 3 欄給得出視窗 handle 的是第 7 種
- 照 `AGENTS.md` 的 Look before driving 讀 `~/.ai_coc/state.json`. 第 7 種以外, farm subagent 還在跑就照 `share-emulator` 的「借, 用完還」先把模擬器拿回來, 模擬器只有一台; 它的迴圈多半已經跟著模擬器掛掉了, 那就等它的回報
- **「乾淨的重開」不用先問, 你自己判斷, 做完跟他講** (使用者 2026-11-06: 「下次這種重開不用問我 你就自己判斷就好」). **正常關不掉的才強制結束, 也不用先問** (使用者 2027-01-01: 「你自己來就好」), 照「強制結束」那一節做. 雷電上 `ai_coc launch --restart emulator` 不算乾淨的重開, 不要用它: 它不等 `dnplayer.exe` 跟 `Ld9BoxHeadless.exe` 收掉就開 (`adapters/ldplayer.py` 的 `restart_instance`), 碰上第 2 種會開在舊的程序上面 (雷電上就是 `quit` 再 `launch`, 見 `adapters/ldplayer.py` 的 `restart_instance`). 不帶 `--restart` 的 `ai_coc launch` 跑之前講一聲就好: 遊戲開不起來的時候 `ensure_coc` 會自己重開一次實例
- **雷電佔的記憶體長大了也自己重開** (使用者 2027-01-01: 「平常遇到這種問題 也能自己重開阿」). `Ld9BoxHeadless.exe` 的認可記憶體 (`PagedMemorySize64`) 打資源時一天約多 15 GB, 重開就放掉. 整台電腦剩的認可額度 (`Win32_OperatingSystem` 的 `FreeVirtualMemory`) 不到 25 GB, 就趁模擬器閒著、離下一件到點還遠的時候照「乾淨的重開」做
- 使用者可能正在模擬器或手機上玩 (`AGENTS.md` 的 Driving the game), 有疑慮就問
- 每個 `ai_coc` 指令都帶 `--agent`、`--session`、`--mission` (`AGENTS.md` 的 Say who is driving), `look.py` 不用

## 讀狀態 (雷電)

雷電的安裝目錄從 Windows 的解除安裝登錄找 (`adapters/ldplayer.py` 的 `detect_install_path`). **路徑不會是問題**: 設定指向雷電的時候, 每個指令 log 的前幾行都印著 `LDPlayer install root`, 有這一行就是找到了. 下面的 `ldconsole` 就是那個目錄裡的 `ldconsole.exe`.

下面寫的 `--index 0`、`leidian0.config`、`index=0|` 都是 instance 0, 那是那天那台唯一的 instance. `config.json` 的 `adb_serial` 對到哪個 index 看 `adapters/ldplayer.py` 的 `serial_for` (5555 是 0, 每多一號加 2).

- `ldconsole list2`: 一行一個 instance, 欄位順序在 `models.py` 的 `LDPlayerInstanceInfo`. 要看的是第 5 欄 Android (0 關著, 2 開機中, 1 起來了), 第 6 欄雷電視窗的 pid (-1 是沒在跑), 最後三欄寬、高、dpi, 應該是 `1600,900,240`
- `ldconsole isrunning --index 0`: `running` 或 `stop`
- 程序: `dnplayer.exe` 是雷電的視窗, 命令列 `index=0|`, 多了 `from=repairer` 的是雷電的修復工具重開的; `Ld9BoxHeadless.exe` 是 VM 本體
- ADB: `look.py` 截得到圖就是通的
- 設定檔是安裝目錄的 `vms\config\leidian0.config`, **只讀不改** (理由見第 3 種). 看 `advancedSettings.resolution` 跟 `resolutionDpi`, `basicSettings.adbDebug` (沒有這一行就是 ADB 關著), `statusSettings.isNewPlayer`

## 七種壞法

### 1. 還在開機: 閃退之後雷電在修復

症狀: `ai_coc` 印了一串 `LDPlayer reported 1 instance(s)`, 半分多鐘後報 `模擬器尚未開放 ADB 連接埠：127.0.0.1:0`. 程式等開機只等 `adapters/emulator.py` 的 `BOOT_POLLS` 乘 `POLL_GAP`, 等完就拿還沒開好的 ADB 去開遊戲.

量到的: 正常冷開機 24 秒 ADB 就通. 雷電被強制結束之後再開, 它的修復工具會把視窗關掉再開一次 (`list2` 的 Android 欄 2 → 0 → 2 → 1, 新的 `dnplayer.exe` 帶 `from=repairer`), 82 秒才通.

處理: 不要動它. 等 Android 欄變 1 而且 `look.py` 截得到圖, 再跑 `ai_coc launch`. 修復到一半關掉或再開一次, 只會從頭再來.

等到哪裡為止: 三分鐘還沒好, 或者 Android 欄停在 2 而 VM 沒起來 (第 7 欄 -1, 也沒有 `Ld9BoxHeadless.exe`), 就不是修復了. 後面那種是 `adapters/ldplayer.py` 的 `QUIT_SETTLE` 註解寫的卡死, 照「乾淨的重開」做一次.

### 2. `ldconsole` 看不到還在跑的雷電

症狀: `list2` 說沒在跑 (Android 0, pid -1), `isrunning` 說 `stop`, 可是 `dnplayer.exe index=0|` 還在, 有時沒有視窗, `Ld9BoxHeadless.exe` 也常常在. `quit` 跟 `quitall` 碰不到它.

**這不是殘留, 雷電多半是活的.** 2026-09-26 遇到好幾次, ADB 每次都通: 一台剛打完一小時的資源、使用者沒有關它; 一台使用者從圖示剛打開、有視窗, 開起來之後好幾分鐘 `list2` 都是 0. VM 自己的紀錄 (`vms\leidian0\Logs\VBox.log`) 一直正常寫, `look.py` 截得到 1600x900 的 Android 桌面. `list2` 為什麼會看不到, 還沒查出來. 有個 agent 把它當殘留直接結束, 等於親手關掉一台好好的模擬器.

先排除第 1 種: 修復到一半 `list2` 也會有十幾秒是 Android 0, 那時跑任何會開模擬器的指令都會讓修復重來. 至少看一分鐘都是這樣, 而且那個 `dnplayer.exe` 的命令列沒有 `from=repairer`, 才是這一種.

**是這一種就先用 `look.py` 看一次, 截得到圖就直接跑 `ai_coc launch`.** `ai_coc` 不管 `list2` 怎麼說都會問 ADB (`adapters/ldplayer.py` 的 `enumerate_instances`), 開機完成就照常開遊戲, log 裡會有一行 `LDPlayer lists instance 0 as down, but its ADB answers`. 站上村莊就沒事了. 截得到圖而 `ai_coc launch` 還是站不上村莊, 就不是 `list2` 的問題了, 照症狀對其他幾種.

**截不到圖就不要跑 `ai_coc launch`**: ADB 不通時它照 `list2` 當成關著, `isrunning` 又說 `stop`, `ensure_coc` 就會在舊的 `dnplayer.exe` 跟 `Ld9BoxHeadless.exe` 還在的時候下 `ldconsole launch` (`adapters/emulator.py` 的 `ensure_coc` 跟 `ldplayer.py` 的 `launch_instance`), 正是「不要做的事」擋的那一條. 這時才往下處理.

處理: `quit` 碰不到它, 照「強制結束」做.

### 3. 設定被洗掉

症狀: `list2` 最後三欄變成 `1920,1080,280`, 或者 Android 欄已經是 1 很久了 ADB 還是拒絕連線, 設定檔裡沒有 `basicSettings.adbDebug`. `ai_coc` 也會報 `127.0.0.1:0`, 但是一開始就報, 不像第 1 種要等半分多鐘: Android 已經是 1, `ensure_coc` 就不等開機. 雷電的 `reboot` 會這樣 (程式碼已經不用它), 被強制結束之後也會.

**強制結束之後, 壞掉會晚一輪才看得出來.** 2026-09-26 兩次都是這個順序: 雷電被強制結束 (一次是 agent, 一次是使用者在工作管理員); 下一次開機, 雷電把 `vms\config\leidian0.config` 整份重寫成新機器 (`isNewPlayer` 變 `true`, 手機型號換掉, 解析度跟 `adbDebug` 那幾行不見), 可是這一次開起來還是 1600x900、ADB 也通, 看起來沒事; 再下一次開機才變成 1920x1080、ADB 關著. 所以看到設定檔被重寫, 就知道下一次開機會壞. 同一段時間 `log` 資料夾沒有新的 crash 紀錄, 看不出是雷電哪個部分重寫的.

**關雷電用右上角的 X 或 `ldconsole quit`, 不要用工作管理員.** 那天兩種都在 8 秒內把視窗程式跟 VM 乾淨關掉, 沒有一次洗掉設定. X 的行為看設定畫面的「關閉設定」, 設定檔的 `statusSettings.closeOption` 是 1 的時候就是「直接關閉」; 設定檔被重寫之後這一欄會不見, 按 X 變成先跳一個提示.

**乾淨的 `quit` 也擋不住.** 2026-09-26 22:21, 當時的排程重開 (`ldconsole quit`, 等 10 秒, `launch`) 開回來當下設定檔就被重寫: 1920x1080、DPI 280、ADB 關著, 同一次開機就壞, 不是晚一輪. 那一次前後沒有 crash 紀錄; 同一天下午雷電閃退過兩次, 另一個 session 也重開過它好幾次, 是不是那時埋下的查不出來. 所以任何重開都可能洗掉設定, 不必要就不要重開 (排程重開因此拿掉了), 重開完照「改完確認」那一段看設定還在不在. 那次使用者在設定畫面打開 ADB 之後不用重開就通了; 解析度那次沒有跟著改到, 要不要重開才生效還沒量過.

處理: **請使用者在雷電的設定畫面改回來, 你不要自己修**: ADB 偵錯開本地連接, 解析度 1600x900, DPI 240. 他在設定畫面改完, 設定檔的 `basicSettings.adbDebug` 那天看過 1 跟 2, 兩次 ADB 都通.

為什麼不自己修: 那天用 `ldconsole modify` 加手改設定檔的步驟修了三次, 三次都失敗, 還把雷電弄成每次開機都把自己當成新機器重寫設定檔 (`isNewPlayer` 變 `true`, 手機型號每開一次就換一個), 又把 ADB 關了一次. 其中一次是 Git Bash 的 `sed -i` 把設定檔的 CRLF 悄悄換成 LF. `ldconsole modify` 改得了解析度, 但沒有 ADB 的選項.

改完確認: `list2` 最後三欄 `1600,900,240`, `look.py` 截得到 1600x900 的圖, `isNewPlayer` 是 `false`. 那天他改完解析度之後實例重開過 (`list2` 的 pid 換了), 還是舊解析度的話請他重開一次模擬器. `isNewPlayer` 還是 `true` 那天沒遇過, 請人. 手機識別碼那天換了好幾次, 遊戲帳號一直登著, 這個不用擔心.

上面的紀錄都是 2026 年的舊版雷電. 2027-01-01 使用者更新到 14.0.42.0, 他覺得洗設定是舊版才有的毛病; 新版乾淨重開過一次, 設定都在, 強制結束還沒試過.

### 4. 遊戲程序在, 畫面卻是桌面

症狀: `ai_coc launch` 回 `at_village: false`, log 裡是 `Gave up after 180s waiting for the game: the game is not on a display yet`. ADB 不通也會寫同一句, 所以先用 `look.py` 確認: 截得到圖, 1600x900, 畫面是雷電的桌面, 才是這一種.

先認得正常的樣子: 那天連拍到的遊戲啟動, 頭十幾秒依序是 Play 遊戲的登入橫幅、SUPERCELL 標誌, **大約第 9 秒會跳回桌面一兩秒**, 然後遊戲自己回來. 所以一張桌面不代表失敗, 連拍十幾秒再判斷.

處理: 再跑一次 `ai_coc launch`. 那天出事的那一次 log 有 `The session was dropped; restarting the game` (當時的程式還分不出是不是另一部裝置登入), 而且剛好是設定剛被洗成新機器之後; 當時沒留畫面, 原因沒查到, 之後重跑都正常. 再遇到就連拍留證據.

**`look.py` 拍到的不是桌面而是雷電自己的儲值廣告**: 等村莊的指令 (`launch`、`world`、`status`、打資源回村莊) 現在認得它, 自己按它右上角的 X 關掉, log 是 `LDPlayer's top-up promotion is covering the village; pressing its X` (打資源回村莊、`world` 坐船前後的那一段寫 `is over the game`), 廣告上別的東西一律不按 (它賣真錢). 2026-11-06、11-20 兩次留下的紀錄都是 `the village has not painted yet`, 也就是找得到遊戲的 display, 這條路有效. 指令還是等滿 180 秒放棄而畫面是廣告, 就是廣告換了樣子讀不出來, 或者像 2026-10-25 那兩次寫的, 焦點在廣告上而找不到遊戲的 display (`the game is not on a display yet`, 那天沒留 log): 手動點 X 關掉 (`adb -s <adb_serial> shell input tap 1216 167`, `ai_coc tap` 照焦點找 display 一樣可能找不到), 把 `look.py` 那張圖留下來交給 `watch-and-fix` 修判讀.

**`look.py` 拍到 Google Play 的「有可用的更新」, 部落衝突那一頁** (前景是 `com.android.vending`; 雷電的儲值廣告可能蓋在上面, 照上一段先點它的 X): 遊戲要先更新才登得進去, 不是他在用模擬器. **不用問, 直接按「更新」** (使用者 2026-12-15 定的: 「以後有這問題就自己更新就好」): `adb -s <adb_serial> shell input tap 990 562`, 再用 `look.py` 連拍到前景回到 `com.supercell.clashofclans` (那次 23 MB, 半分鐘就裝好, 遊戲自己開起來), 然後 `ai_coc launch`. 站上村莊就照原本的事接著做, 回報講更新到哪一版 (`adb -s <adb_serial> shell dumpsys package com.supercell.clashofclans` 的 `versionName`); 更新之後指令大面積讀不到, 照 `game-update`.

### 5. 雷電說在跑, ADB 卻是 `device offline`

症狀: 打到一半 `ai_coc` 報 `adb read timeout`, 之後每一輪都是 `ADB 連線失敗 127.0.0.1:5555：device offline`, 連三輪 `emulator_silent` 迴圈就自己收掉; `look.py` 也報同一句. `list2` 卻一切正常: Android 欄 1, 有 pid, `1600,900,240`.

處理: 照「乾淨的重開」做. 2026-11-06 這樣修好過一次: `quit` 10 秒內程序都收掉, `launch` 14 秒後 Android 欄變 1, 但 ADB 又過了半分多鐘才從 `offline` 變回 `device`, 這段時間 `look.py` 照樣報 `device offline`, 等它就好, 不算沒修好. 開遊戲時跳出第 4 種的儲值廣告.

### 6. 雷電說在跑, ADB 卻是 `device not found`: 對外連線的程序沒在

症狀: 雷電剛重開完, 或開著開著, `list2` 一切正常 (Android 欄 1, 有 pid, `1600,900,240`), 設定檔也還有 `basicSettings.adbDebug` (沒有的是第 3 種), 過了幾分鐘 `look.py` 還是報 `ADB 連線失敗 127.0.0.1:5555：device '127.0.0.1:5555' not found`. 兩件事對得上就是這一種: 沒有 `VBoxNetNAT.exe` 這個程序, 也沒有程序在聽 5555 (`Get-NetTCPConnection -LocalPort 5555 -State Listen` 是空的). `VBoxNetNAT.exe` 是雷電的 VM 對外連線用的, ADB 跟遊戲的網路都走它, 所以遊戲這時也連不上.

處理: 照「乾淨的重開」做, 不要等它自己好. 2027-01-01 使用者自己重開一次之後碰到, 六分鐘後還是這樣, 再乾淨重開一次, 23 秒就有 `VBoxNetNAT.exe` 在聽 5555.

### 7. 雷電沒閃退, 只是主視窗被最小化又藏起來

症狀: 使用者說雷電閃退了、視窗不見了, 可是 `list2` 一切正常 (Android 欄 1, 有 pid, `1600,900,240`), `isrunning` 說 `running`, `dnplayer.exe` 跟 `Ld9BoxHeadless.exe` 還在, `look.py` 截得到圖. 真的閃退過不了這幾項. `(Get-Process dnplayer).MainWindowHandle` 是 0, 但 `list2` 第 3 欄的視窗 handle 還在.

處理: 不要重開, 用那個 handle 把視窗叫回來 (`0,` 換成那台的 index):

```powershell
$row = & "<雷電安裝目錄>\ldconsole.exe" list2 | Where-Object { $_ -like '0,*' }
$user32 = Add-Type -Name User32 -Namespace Win32 -PassThru -MemberDefinition '[DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);'
$user32::ShowWindowAsync([IntPtr][long]$row.Split(',')[2], 9)  # SW_RESTORE
```

`MainWindowHandle` 變回那個 handle 就是修好了. 這不碰遊戲, 迴圈照跑, 不用借模擬器, 也不用跑 `ai_coc launch`. 2027-01-01 這樣馬上叫回來過.

原因是按到雷電的老闆鍵, 它會把整個視窗藏起來 (使用者 2027-01-01 按過確認). 是哪一組看設定檔的 `hotkeySettings.bossKey`: 那天 `modifiers` 2 加 `key` 81, 就是 Ctrl+Q, 而且 Ctrl+Q 在 Windows 上已經被登記成整台電腦通用的快捷鍵, 所以在別的程式裡按到也可能觸發. 叫回來之後告訴他是哪一組, 不想再誤觸就在雷電設定的快捷鍵改掉.

## 乾淨的重開

不用先問 (見「動手之前」), 只做一次, 照這個順序, 做完跟使用者講. 任何重開都可能洗掉設定 (第 3 種), 不必要就不要做.

1. `ldconsole quit --index 0`
2. 等 `isrunning` 說 `stop` 而且 `dnplayer.exe` 跟 `Ld9BoxHeadless.exe` 都不見了 (理由見「不要做的事」的 `ldconsole launch` 那條). 那天都是幾秒內; 一分鐘還在就照「強制結束」做. `Ld9BoxSVC.exe` 有時會一直留著, 不用等它
3. 再多等十秒 (`adapters/ldplayer.py` 的 `QUIT_SETTLE` 寫了為什麼)
4. `ldconsole launch --index 0`, 等 Android 欄變 1 而且 `look.py` 截得到圖
5. `ai_coc launch`

這樣還站不上村莊, 就是該請人的時候.

## 強制結束

只有兩種情況才做, 不用先問: `quit` 了一分鐘程序還在, 或第 2 種而 `look.py` 截不到圖. 關得掉的一律照「乾淨的重開」: 強制結束可能把設定洗掉, 晚一次開機才看得出來 (第 3 種).

1. `Stop-Process` 那個 `dnplayer.exe` (`index=0|`) 跟 `Ld9BoxHeadless.exe`, 別的程序都不動
2. 等兩個都不見了再多等十秒, `ldconsole launch --index 0`
3. 照第 1 種等滿三分鐘, 中間不要 `quit`, 也不要再開一次: 雷電會先自己修復. 那天一次 82 秒後正常起來; 另一次重開之後沒多久就被 `quit` 過, 重開的那台 `list2` 一樣看不到
4. `look.py` 截得到圖之後, 先看設定檔的 `isNewPlayer`、解析度跟 `adbDebug`, 再做第 5 步: 遊戲沒起來的時候 `ai_coc launch` 會自己再重開一次模擬器, 而被重寫的設定就是下一次開機才壞. 被重寫了就當下跟使用者講, 請他在設定畫面改好; 這一次開機還能用, 照樣做第 5 步, 他改好之前不要再重開
5. `ai_coc launch`

做完跟使用者講為什麼要強制結束、設定還在不在. 只做一次, 還是站不上村莊就請人.

## 不要做的事

- 不要 `ldconsole reboot`
- 不要為了「重現閃退」去強制結束模擬器. 那天就是這樣把設定洗掉的. 要強制結束的只有「強制結束」那一節的兩種情況
- 不要手改 `leidian0.config`, 理由在第 3 種
- 不要在 `dnplayer.exe` 或 `Ld9BoxHeadless.exe` 還在的時候 `ldconsole launch`. 那天有三台雷電開出來就沒有視窗、使用者叫不出來: 兩次開的時候舊的確定還在或剛被結束十秒, 第三次舊的 VM 已經關了一分多鐘, 舊的 `dnplayer.exe` 在不在沒記到. 等兩個都不見了才開的那次有視窗
- 不要自己下 `adb connect` / `adb disconnect`, 看 ADB 用 `look.py`: 每次 connect 都在雷電那端開一條新連線, 雷電的 port forward 曾經因此整個掛掉 (`.agents/skills/dev-rules/references/runtime.md` 的 Adapters)
- 不要用 uiautomator2 那類工具看畫面或點 (MuMu 自己的 `mumu-control` 也是): 它們只對 display 0, 在 MuMu 上那是桌面, 遊戲畫在自己的 display 上, 而且遊戲的 view tree 是空的; 那邊看到桌面不代表遊戲掛了
- 同一招不要連試

## 什麼時候請人

- 第 3 種, 一定; 他改完之後 `isNewPlayer` 還是 `true`, 再請一次
- 一次乾淨的重開, 或一次強制結束再開之後, 還是站不上村莊
- 看不到的東西: 模擬器視窗上的對話框, 截桌面沒被授權
- 你的 shell 看不到雷電的視窗 (「動手之前」), 模擬器又真的要修
- 指令回 `outcome` 是 `session_taken` (exit code 1, log 有 `Another device has logged in to this account`): 不是模擬器壞了, 他多半正在手機上玩. 重跑會把登入搶回來, 把他踢掉 (`AGENTS.md` 的 Driving the game), 告訴他, 他說可以才跑. 託管裡不問他: 照 `takeover` 的「停」五分鐘後自己登入回去

請人的時候講清楚四件事: 看到什麼 (附圖), 試過什麼, 要他改哪裡、改成什麼, 他改完你怎麼確認. 他說改好了, 照下一節驗.

## 修好的標準

第 7 種照它那一節驗. 其他的: `uv run --no-sync ai_coc launch` 回 `at_village: true`, 而且你看過 `look.py` 截的那一張: 1600x900, 站在村莊上, 鏡頭停好 (拉到最遠; 花錢買的場景會再拉近一次, 回到免費場景的大小). 發給使用者. 修完照 `share-emulator` 的「借, 用完還」`giveback`, 借沒借到 farm subagent 都一樣; 借到了就在回覆裡講一聲: 使用者看不到 subagent 的輸出.
