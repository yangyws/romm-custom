<div align="center">
  <img src=".github/resources/isotipo.png" height="180px" width="auto" alt="RomM Logo">

  <p><b>語言 / Language：</b> <a href="README.md">English</a> | <a href="README.zh-TW.md">繁體中文</a></p>

  <h3>
    RomM Minerva BT — 支援 Minerva 雲端 BT 按需下載的自架復古遊戲庫管理器
  </h3>
</div>

---

## 簡介

本儲存庫（`yangyws/romm-minerva-bt`）基於官方開源專案 [RomM (`rommapp/romm`)](https://github.com/rommapp/romm) 打造，完整保留 RomM 的多平台遊戲庫管理、多來源中繼資料刮削、存檔同步與 RetroAchievements 成就追蹤，並額外整合 **Minerva 雲端遊戲清單 + Aria2 單檔按需 BT 下載系統** 與 **外部掌機 App（如 `R-Shop-zh`）遠端觸發 API**。

---

## 🚀 `romm-minerva-bt` 專屬擴充：雲端 BT 按需下載系統

### 1. 雲端遊戲清單整合至遊戲庫
- 在「遊戲庫」或各平台頁面內，可直接透過**膠囊開關**勾選對應模擬器平台的 Minerva 雲端遊戲清單（非同步載入、不阻塞畫面）。
- 雲端清單會直接匯入 RomM 遊戲庫（標記為 `missing_from_fs=True`），**不佔用 NAS 磁碟空間**。
- 遊戲卡片右上角提供高對比狀態徽章，一眼區分 **「雲端」**（尚未落地於 NAS）與 **「本地」**（NAS 已有實體 ROM），並支援在篩選條件中篩選雲端項目。

### 2. 單檔按需 Aria2 BT 下載（零做種）
- 內建 Aria2 RPC 整合，點擊任一款雲端遊戲即可**僅下載該單一遊戲檔案**（透過 `bt-metadata-only` 兩階段解析與 `select-file` 單檔選取，不下載整包種子、不長期做種佔空間）。
- 內建 **Minerva BT 任務總管**，即時顯示該平台的下載進度、速度（KB/s、MB/s）、剩餘時間，並支援**暫停、繼續與取消**。
- 下載完成後自動搬移至對應平台資料夾、更新資料庫與 `RomFile` 紀錄，頁面會自動刷新並將卡片徽章由「雲端」即時切換為「本地」。

### 3. 封面非同步背景預載
- 支援針對各平台啟動封面背景預載，畫面上提供 `已下載 / 總數` 進度條、即時下載速度與預估剩餘時間，並正確處理無封面遊戲避免無限轉圈。

### 4. 外部 App API 整合（支援 [R-Shop-zh](https://github.com/yangyws/R-Shop)）
所有雲端 BT 功能皆已封裝為受 RomM 權限驗證（支援 Bearer Client Token / Basic Auth）保護的 REST API，讓 Android 掌機前端（例如 `R-Shop-zh`）可以直接瀏覽雲端清單並遠端觸發 NAS 下載：

| 方法 | 端點 | 說明 |
| :--- | :--- | :--- |
| `POST` | `/api/minerva/download-rom/{rom_id}` | 依 RomM 的 `rom_id` 自動比對 Minerva 索引並啟動 NAS Aria2 單檔 BT 下載，回傳任務 `gid` |
| `GET` | `/api/minerva/tasks` | 查詢目前 Aria2 BT 任務清單、下載進度（`completed_length` / `total_length`）、速度（`download_speed`）與狀態（可帶 `?platform_folder=` 篩選） |
| `POST` | `/api/minerva/tasks/{gid}/pause` | 暫停指定 `gid` 的 BT 下載任務 |
| `POST` | `/api/minerva/tasks/{gid}/resume` | 繼續指定 `gid` 的 BT 下載任務 |
| `DELETE` | `/api/minerva/tasks/{gid}` | 取消並移除指定 `gid` 的 BT 下載任務 |
| `GET` | `/api/minerva/rom-availability/{rom_id}` | 查詢指定 `rom_id` 是否已有 Minerva 雲端索引可供 BT 下載 |
| `POST` | `/api/minerva/library/rename-zh` | 批次將指定平台或清單內的 ROM 名稱更新為繁體中文對照名稱 |

> **搭配 `R-Shop-zh` 運作流程**：在掌機點選標有 `☁ BT` 的雲端遊戲 → R-Shop 自動呼叫 `POST /api/minerva/download-rom/{rom_id}` 觸發 NAS BT 下載並輪詢 `/api/minerva/tasks` 顯示進度（支援於 App 內直接暫停／繼續／取消）→ NAS 下載並匯入完成後，R-Shop 自動接續下載 ROM 到掌機本機。

---

## 核心原版功能

- 支援 **400+ 種主機與掌機平台**，完整管理多光碟遊戲、DLC、Mod、漢化補丁與說明書
- 自動從 **IGDB**、**ScreenScraper**、**LaunchBox**、**MobyGames**、**SteamGridDB** 抓取中繼資料與封面截圖
- 整合 **RetroAchievements** 成就追蹤與跨裝置存檔／即時存檔同步
- 內建線上 ROM Patcher（可即時套用漢化／改版補丁）
- 細粒度使用者權限管理、Client API Token 與 OIDC 單一登入
- 選用網頁模擬器 EmulatorJS（若僅作為 NAS 遊戲庫搭配掌機使用，可設 `DISABLE_EMULATOR_JS=true` 關閉網頁遊玩按鈕）

---

## 🐳 Docker 部署方式

本專案透過 GitHub Actions 自動建置並推送映像檔至 GHCR：`ghcr.io/yangyws/romm-minerva-bt:latest`。

在既有的 `docker-compose.yml` 中，將 `romm` 服務的 `image` 指向客製映像檔即可（若不需要網頁遊玩功能可加上 `DISABLE_EMULATOR_JS=true`）：

```yaml
services:
  romm:
    image: ghcr.io/yangyws/romm-minerva-bt:latest
    container_name: romm
    restart: unless-stopped
    environment:
      - DB_HOST=romm-db
      - DB_NAME=romm
      - DB_USER=romm-user
      - DB_PASSWD=your_password
      - ROMM_AUTH_SECRET_KEY=your_secret_key
      # 選用：停用網頁 EmulatorJS 直接遊玩功能
      - DISABLE_EMULATOR_JS=true
    volumes:
      - romm_resources:/romm/resources
      - romm_redis_data:/redis-data
      - /path/to/your/library:/romm/library
      - /path/to/your/assets:/romm/assets
      - /path/to/your/config:/romm/config
    ports:
      - 8080:8080
```

---

## 授權條款

本專案延續上游 RomM 採用 **AGPL-3.0** 授權。RomM 不提供亦不託管任何版權遊戲檔案，請僅用於管理與存取您合法擁有的遊戲備份。
