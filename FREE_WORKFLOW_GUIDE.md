# 燙金箔技術情報擷取與審核

## 每週作業

- 每週一台灣時間 **08:30** 擷取上一個完整週（週一至週日）。來源包含 PostPress、Packaging Impressions、Printing Impressions、The Packaging Portal、Foilco 官方 RSS、KURZ 官網，以及 Google News RSS。搜尋涵蓋 Labels & Labeling、API Transfer 與 KATANI 的網域。來源清單和關聯詞可在 `scripts/update_weekly.py` 調整。
- 候選少於 6 則時，會查詢部分產業及 Foilco 的公開日期索引，並在 Google 結束後視有效候選數啟用 Bing。Google 全部失敗也會啟用 Bing。補抓指定日期時一律查詢日期索引。若單一索引回傳 100 則，請改按週重跑以降低漏收。
- 來源回應 HTTP 429 或臨時錯誤時，最多嘗試三次。依 `Retry-After` 或退避延遲重試，最多等待 20 秒。伺服器要求等待更久，或同站達流量限制重試上限時，先略過該站，繼續其他來源。Actions 日誌記錄各來源讀取、排除及錯誤狀況。所有來源皆失敗時，工作流程失敗並保留儲存庫中的待審資料。
- 篩選優先使用熱燙、冷燙、數位裝飾和印刷品質相關詞。市場預測、手作燙金等會排除。相同原文網址或正規化標題合併，來源優先採直接原文網址。若只有轉址，可作為查找線索。
- 使用 Argos Translate 和 OpenCC 製作臺灣繁體中文標題初譯。翻譯工具、模型下載或個別初譯失敗時，候選保留原標題供人工翻譯。整個流程不用 API 金鑰，也沒有新增付費 API。
- `data/pending_news.json` 提供最近一批排程候選。歷史候選依區間留存在 `data/pending_archive/`，索引為 `data/pending_index.json`。首次執行保留現有舊期；同區間重跑合併舊候選及新線索。指定日期回補寫入歷史區間。候選資料供公開編輯台查閱，只放原本即公開的資料。

## 人工審核與發布

1. 開啟[週報審稿工作台](https://scientia2027-ops.github.io/foil-tech-intelligence/editor.html)，選擇新聞區間，開啟候選連結並勾選值得審查的新聞。
2. 將「複製勾選的候選 JSON」的內容與工作台提示詞交給 ChatGPT。模型可協助整理編輯稿。人工逐則核對原文、實際發布日、產品型號及原文宣稱，校對臺灣繁體中文和工程判讀。
3. 將編輯稿 JSON 貼回工作台，人工確認後將 `approved_by_editor` 改為布林值 `true`，再按欄位檢查並下載。每則新聞須有唯一 `id`、原始標題、來源、直接 HTTPS 原文網址和有效發布日。核對廠商宣稱與工程假設是否有清楚標示。
4. 將完成的 `reviewed_import.json` 上傳至 GitHub 的 `data/`，於 [Import reviewed weekly intelligence](https://github.com/scientia2027-ops/foil-tech-intelligence/actions/workflows/import-reviewed.yml) 手動執行。若更新已發布週報，請上傳完整新版並勾選 `replace_edition`。原始週報發布日期會保留。
5. 確認網站歷史週報與新的月報結果。Pages 上只公開正式週報資料及公開候選；匯入用 JSON 不打包到 Pages。GitHub 儲存庫仍可能公開，請勿將未授權或機密資料上傳。

## 回補 2026 年 11 月

1. 在 [Weekly free RSS and preliminary Chinese translation](https://github.com/scientia2027-ops/foil-tech-intelligence/actions/workflows/weekly-news.yml) 手動執行，`start_date` 輸入 `2026-11-01`，`end_date` 輸入 `2026-11-30`。歷史索引和搜尋引擎的涵蓋率有差異，回補是可找到的公開線索。
2. 到編輯台選擇該日期區間，按實際原文日期審核後匯入。期別 `id` 請使用正確 ISO 週碼。若分週匯入，各週依序上傳和執行，等前一份匯入完成再更新匯入檔。
3. 至 [Monthly technical decision deck](https://github.com/scientia2027-ops/foil-tech-intelligence/actions/workflows/monthly-report.yml) 手動執行，`month` 輸入 `2026-11`。月報按原文發布日取用已核准新聞，因此 12 月才審完的 11 月新聞仍可收錄。每月 1 日台灣時間 09:30 的原排程繼續產出上月月報。

## 部署與驗證

在 GitHub 目標分支最新版本套用交付補丁。先執行無網路回歸測試與擷取試跑。儲存庫使用既有 GitHub Actions 寫入權限即可，不需新增 Secrets。

```sh
git apply --check /path/to/foil-tech-intelligence.patch
git apply /path/to/foil-tech-intelligence.patch
python -m unittest discover -s tests -v
node tests/test_monthly_selection.cjs
python scripts/update_weekly.py --dry-run --no-translate
python scripts/update_weekly.py --from 2026-11-01 --to 2026-11-30 --dry-run --no-translate
```

部署後先跑回補擷取，核對候選索引及各來源診斷，再走人工匯入與月報重跑。若需回復程式，以 Git revert 撤回程式變更，已累積的公開候選及正式週報保留。GitHub Actions 的擷取、匯入及月報共用同一分支的寫入群組，操作時請依序執行。
