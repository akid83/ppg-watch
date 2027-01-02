# PPG 手錶讀取工具

用瀏覽器直接讀 XenonHRV PPG 手錶的即時脈波：靜坐量 HRV，或運動時看心率。

- 使用網址：https://akid83.github.io/ppg-watch/
- Mac、Android：用 Chrome 開。iPhone：用 Bluefy 開（Safari 不支援網頁藍牙）。
- 量到的資料只留在自己的裝置，不會上傳。**不要把健康資料放進這個公開專案。**
- 網頁在 `gh-pages` 分支的 `index.html`，推上去就會自動更新。

僅供自我觀察，不是醫療器材。

## 整晚接收（Linux 小主機）

`angle/` 是用小主機的藍牙整晚收資料的程式。資料只存在那台電腦的 `~/ppg-data`，不會上傳。

- 安裝：`bash angle/install.sh`（需要 bluez）
- `ppg find` 測訊號｜`ppg start` 開始（最長 10 小時）｜`ppg status` 看狀況｜`ppg stop` 停止並看結果
