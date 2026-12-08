# edits/

社群送來的修改申請，一份一個檔案（`issue-{編號}.json`），由 issue 自動產生（`scripts/issue-to-edit.mjs`）。

**新增專案**也是同一種檔案，差別是帶 `"create": true`、不帶 `record`，每個欄位的 `from` 都是 `null`。
這個 base 的筆數超過 Airtable 免費方案的上限，不能新增列，所以寫回時是填進專案表的空白列（2026-05-02 匯入時留下的），
寫進哪一筆會留言在 PR 上。沒照表單寫的 issue，由維護者照同樣格式手寫一份、開 PR。
合併前可以在同一份申請檔補上 `標籤`（選項名稱的陣列）與 AI insight 的三個欄位，一次寫進去。

兩份表單的「討論的地方」是同一格：g0v Slack 頻道（`#名稱`、頻道網址或封存站網址）寫進 `slack channel`，其他網址寫進 `non-slack`。
頻道名稱拿 g0v Slack 封存站的公開清單核對，找不到只在 PR 上提醒、不擋。改到討論的地方時，AI insight 的「討論在哪裡」那一行也要一起改。

AI insight 的批次寫回也走這裡，一個專案一個檔案（`insight-{record id}.json`），格式相同、沒有 `issue` 欄位。
用這條路而不是 CSV 匯入，是因為 2026-12-01 那批用 Airtable 的 CSV 匯入時，多行欄位每一行開頭都被多塞了一個空格，前四列還整個沒匯進去。

這裡**不是資料**：Airtable 才是正本，`data/` 是每天從 Airtable 重寫的鏡像。
申請合併進 main 之後，`.github/workflows/apply-edits.yml` 會用 `scripts/apply-edit.mjs` 寫回 Airtable，
下一次週一的同步再把結果帶回 `data/`。

寫回之前會比對 Airtable 現在的值是否還是申請時的值（`from`）；不是的話整份不寫，在 PR 上留言。
