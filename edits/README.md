# edits/

社群送來的修改申請，一份一個檔案（`issue-{編號}.json`），由 issue 自動產生（`scripts/issue-to-edit.mjs`）。

AI insight 的批次寫回也走這裡，一個專案一個檔案（`insight-{record id}.json`），格式相同、沒有 `issue` 欄位。
用這條路而不是 CSV 匯入，是因為 2026-12-01 那批用 Airtable 的 CSV 匯入時，多行欄位每一行開頭都被多塞了一個空格，前四列還整個沒匯進去。

這裡**不是資料**：Airtable 才是正本，`data/` 是每天從 Airtable 重寫的鏡像。
申請合併進 main 之後，`.github/workflows/apply-edits.yml` 會用 `scripts/apply-edit.mjs` 寫回 Airtable，
下一次週一的同步再把結果帶回 `data/`。

寫回之前會比對 Airtable 現在的值是否還是申請時的值（`from`）；不是的話整份不寫，在 PR 上留言。
