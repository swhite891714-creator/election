# 2026 地方選舉開票儀錶盤

115 年地方公職人員選舉（直轄市長／縣市長、議員）即時開票儀錶盤，含台灣地圖。

- 資料來源：中央選舉委員會 選舉計票資訊查詢網站 https://vote.cec.gov.tw/
- GitHub Actions 每分鐘抓一次資料，推到 `data` 分支（每次只保留最新一份）。
- 網頁讀取 `data` 分支的 `data.json`。「暫列當選」是依目前票數推算，非正式結果。

手動啟動：Actions → 更新開票資料 → Run workflow。
停止：Actions → 更新開票資料 → ⋯ → Disable workflow。
