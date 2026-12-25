# 台股全市場 VCP × 底部翻多 盤後自動掃描器

零額外套件（只用 Python 3.12 標準函式庫），每天收盤後自動掃描全市場上市（TWSE）+ 上櫃（TPEx）普通股，同時輸出：
1. **VCP 動能突破**（4 道標準 + `流動性獵殺警示`）
2. **底部翻多觀察**（4 道標準 + `反轉失敗警示`）

結果輸出到 `docs/picks.json`，開通 GitHub Pages 後就能直接給 **Muse 空間** `fetch` 讀取。

---

## 為什麼不用 FinMind 逐檔抓全市場？
FinMind 免費方案逐檔抓 1,800 檔會爆 API 額度（429 限流）。本腳本改採：
- **每天例行更新**：用 TWSE `STOCK_DAY_ALL` + TPEx 盤後行情 OpenAPI，**每天只要 2～3 次 HTTP 請求**就能抓完 1,800+ 檔，3 秒跑完、零 API Token。
- **歷史資料**：存在 `data/market.db`（SQLite，保留最近 320 個交易日）。第一次啟用跑一次 `--backfill 260` 即可。
- **FinMind 備援**：若在 GitHub Secrets 設定 `FINMIND_TOKEN`，加權指數（TAIEX）會優先透過 FinMind 取得。

---

## 部署步驟（約 5 分鐘）

1. 在 GitHub 建一個公開 repo（公開才能免費開 GitHub Pages 給 Muse 讀），把這個資料夾 push 上去。
2. 到 repo 的 **Settings → Pages**：
   - Source 選 `Deploy from a branch`
   - Branch 選 `main`、資料夾選 `/docs` → Save
   - 記下你的網址：`https://<你的帳號>.github.io/<repo名>/picks.json`
3. 到 repo 的 **Actions → Daily TW Stock VCP & Bottom Reversal Scan → Run workflow**：
   - **第一次**選 `backfill`（回補過去 260 個交易日，約需 8～12 分鐘，只需跑一次）
   - 之後 **週一～週五 18:10（台灣時間）** 會自動執行 `update` 並更新 `docs/picks.json`。

---

## 本地指令

```bash
# 用內建示意資料測試整條流程與 JSON 輸出
python3 scanner.py --demo

# 第一次回補 260 個交易日
python3 scanner.py --backfill 260

# 每日增量更新並產出 docs/picks.json
python3 scanner.py --update

# 調整門檻後不重抓資料、直接重算 JSON
python3 scanner.py --scan-only
```

---

## 貼給 Muse 的串接段落

把 `<你的網址>` 換成上面的 GitHub Pages 網址：

```text
資料來源（全市場盤後自動掃描 JSON）：
- 主資料網址：DATA_URL = "https://<你的帳號>.github.io/<repo名>/picks.json"
- 頁面載入與點擊「盤後更新」時 fetch(DATA_URL, { cache: "no-store" })。
- 頂部狀態列顯示：資料日期（asof）、大盤環境（market.regime：多頭順風 / 震盪警戒 / 空頭修正）、全市場掃描家數（universe_count）與各頁籤入選數（counts.vcp / counts.bottom_reversal）。
- JSON 頂層包含：
  - vcp[]：給「VCP 動能突破」頁籤（含 flagpole、contractions、pivot、stop、risk_pct、chase_pct、scores、flags、bars）
  - bottom_reversal[]：給「底部翻多觀察」頁籤（含 ll、hl、hl_diff_pct、neckline、stop、risk_pct、scores、flags、bars）
- 所有燈號、總評等級（grade）與型態座標皆由腳本算好，前端直接繪圖與顯示，不自行重算。
- 若 fetch 失敗，優先顯示上次 localStorage 快取並標記「離線快取」；無快取時才提示可手動匯入 picks.json。
```

---

## 注意事項
- `data/market.db` 保留 320 日日 K，檔案大小約數十 MB（在 GitHub 單檔 100MB 限制內）。若未來變大可將 `MAX_KEEP_DAYS` 調降至 `260`。
- 篩選條件刻意設為「確定性可調整」，所有參數都在 [analyzers.py](analyzers.py) 內，你可以依實戰體感微調（例如量能倍數、收縮上限、回檔深度）。
- **免責聲明**：本工具僅供技術型態研究與交易紀律記錄，不構成任何投資建議。
