# LyricListen

[中文](#中文) · [English](#english)

## 中文

用麥克風聽正在播放的音樂（手機、CD、黑膠、收音機都可以），從**你自己的音樂庫**認出是哪一首歌，再把歌曲檔案裡內嵌的同步歌詞（LRC）照著播放進度顯示在全螢幕上。辨識和顯示都在你的電腦上完成，不會上傳任何東西。

### 使用方式

1. 從 [Releases](../../releases) 下載 `LyricListen.zip`，解壓到任何地方，雙擊 `LyricListen.exe`。程式沒有視窗，會待在右下角的小圖示列：在小圖示上按右鍵，可以開啟歌詞頁、複製給其他裝置用的網址，或結束程式。
   - 程式沒有數位簽章，第一次執行時 Windows SmartScreen 會跳出警告，按「其他資訊」→「仍要執行」。
2. 瀏覽器會打開 `https://127.0.0.1:8765/`。憑證是程式自己產生的，瀏覽器會警告一次，選「繼續前往」。
3. 點右下角的齒輪，在「音樂資料夾」填入你的音樂資料夾，按「更新」。程式會替每首歌建立指紋，第一次大約每千首需要 10 分鐘。
4. 播放音樂。認出歌曲後，畫面會顯示封面和歌詞。右下角的聲波圖示可以選擇要用哪一支麥克風。

只有檔案裡有內嵌同步歌詞（FLAC 的 `LYRICS`、MP3 的 `USLT`，帶時間標記）的歌才會顯示歌詞。沒有歌詞的歌只顯示封面。

### 用其他裝置聽

同一個網路裡的手機、平板或筆電，可以打開小圖示選單裡的 `https://<這台電腦的 IP>:8765/`，再從聲波圖示選「這台裝置」的麥克風。第一次有裝置連進來時，Windows 防火牆會詢問是否允許，請允許「私人網路」。

### 資料存放位置

指紋資料庫、憑證、辨識紀錄（`hits.csv`）和錯誤訊息（`log.txt`）都放在 `LyricListen.exe` 旁邊的 `data` 資料夾，大約每千首歌佔 230 MB。要移除程式，刪掉整個資料夾即可。

### 從原始碼執行

需要 Python 3.12、[ffmpeg](https://ffmpeg.org/)（在 PATH 裡），以及：

```
pip install numpy mutagen cryptography pystray pillow
python listen.py
```

打包成 exe（`ffmpeg.exe` 放在專案資料夾）：

```
pip install pyinstaller
pyinstaller --noconfirm --name LyricListen --specpath build --add-data "../page.html;." --add-data "../icon.svg;." --add-data "../icon.ico;." --icon ../icon.ico --noconsole --add-binary "../ffmpeg.exe;." listen.py
```

## English

LyricListen listens through a microphone to whatever is playing (a phone, a CD, vinyl, the radio), recognises the song from **your own music library**, and shows the synced lyrics (LRC) embedded in the song's file, in time with the music, full screen. Recognition and display both happen on your computer; nothing is uploaded.

### Getting started

1. Download `LyricListen.zip` from [Releases](../../releases), unpack it anywhere, and double-click `LyricListen.exe`. It has no window: it sits in the notification area, where right-clicking its icon opens the lyrics page, copies the address for other devices, or quits.
   - The program is not digitally signed, so Windows SmartScreen warns the first time: choose "More info" → "Run anyway".
2. Your browser opens `https://127.0.0.1:8765/`. The certificate is made by the program itself, so the browser warns once: choose to proceed.
3. Click the gear in the bottom right, enter your music folder under "音樂資料夾" (music folder), and press "更新" (update). Every song is fingerprinted; the first time takes about 10 minutes per thousand songs.
4. Play some music. Once the song is recognised, its cover and lyrics appear. The sound-wave icon in the bottom right picks the microphone.

Lyrics show only for songs whose files embed synced lyrics (`LYRICS` in FLAC, `USLT` in MP3, with time stamps). Other songs show their cover alone.

### Listening on other devices

A phone, tablet or laptop on the same network can open the `https://<this computer's IP>:8765/` address in the notification-area icon's menu and pick "這台裝置" (this device) under the sound-wave icon. The first time a device connects, Windows Firewall asks whether to allow it: allow private networks.

### Where data is kept

The fingerprint database, the certificate, the recognition log (`hits.csv`) and error messages (`log.txt`) are kept in the `data` folder beside `LyricListen.exe`, about 230 MB per thousand songs. To remove the program, delete its folder.

### Running from source

Needs Python 3.12, [ffmpeg](https://ffmpeg.org/) on the PATH, and:

```
pip install numpy mutagen cryptography pystray pillow
python listen.py
```

To pack it as an exe, with `ffmpeg.exe` in the project folder:

```
pip install pyinstaller
pyinstaller --noconfirm --name LyricListen --specpath build --add-data "../page.html;." --add-data "../icon.svg;." --add-data "../icon.ico;." --icon ../icon.ico --noconsole --add-binary "../ffmpeg.exe;." listen.py
```

## License

GPL-3.0. The look of the lyrics page, and many of its numbers, follow [Sonora](https://github.com/sonorahq/sonora) (GPL-3.0). The icons are from [Lucide](https://lucide.dev) (ISC). The release bundles an [FFmpeg](https://ffmpeg.org/) build by [Gyan Doshi](https://www.gyan.dev/ffmpeg/builds/) (GPL-3.0; source at [ffmpeg.org/download](https://ffmpeg.org/download.html) and [GyanD/codexffmpeg](https://github.com/GyanD/codexffmpeg)), with its licence as `ffmpeg-LICENSE.txt`.
