<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RChip, RIcon } from "@/lib";
import api from "@/services/api";
import { formatBytes } from "@/utils";

const props = defineProps<{
  lockedPlatform?: string;
  platformHint?: string;
}>();

interface MinervaCatalogItem {
  path: string;
  group_name: string;
  name: string;
  size_text: string;
}

interface MinervaTorrent {
  id: string;
  name: string;
  info_hash: string;
  file_count: number;
  total_size: number;
  source_type?: string;
  created_at: number;
}

interface MinervaFile {
  torrent_id: string;
  torrent_name: string;
  file_index: number;
  file_path: string;
  file_name: string;
  size: number;
}

interface MinervaTask {
  gid: string;
  torrent_id: string;
  file_index: number;
  file_name: string;
  platform_folder: string;
  status: string;
  total_length: number;
  completed_length: number;
  progress_pct: number;
  download_speed: number;
  connections: number;
  num_seeders: number;
  eta_seconds: number | null;
  error: string;
  created_at: number;
}

const PAGE_SIZE = 48;
const REGIONS = [
  { key: "", label: "全部地區" },
  { key: "USA", label: "美版 (USA)" },
  { key: "Japan", label: "日版 (Japan)" },
  { key: "Asia", label: "台/港/中" },
  { key: "Europe", label: "歐版 (Europe)" },
] as const;

const PLATFORM_CATALOG_MAP: Array<[string[], string]> = [
  [["gba", "game boy advance"], "Nintendo - Game Boy Advance"],
  [["gbc", "game boy color"], "Nintendo - Game Boy Color"],
  [["gb", "game boy"], "Nintendo - Game Boy"],
  [["sfc", "snes", "super nintendo"], "Nintendo - Super Nintendo Entertainment System"],
  [["fc", "nes", "famicom", "nintendo entertainment system"], "Nintendo - Nintendo Entertainment System"],
  [["n64", "nintendo 64"], "Nintendo - Nintendo 64"],
  [["3ds", "nintendo 3ds"], "Nintendo - Nintendo 3DS"],
  [["nds", "nintendo ds"], "Nintendo - Nintendo DS"],
  [["psp", "playstation portable"], "Sony - PlayStation Portable"],
  [["ps2", "playstation 2"], "Sony - PlayStation 2"],
  [["ps1", "psx", "playstation"], "Sony - PlayStation"],
  [["md", "genesis", "mega drive"], "Sega - Mega Drive - Genesis"],
  [["gg", "game gear"], "Sega - Game Gear"],
  [["wiiu", "wii u"], "Nintendo - Wii U"],
];

const snackbar = useSnackbar();

const torrents = ref<MinervaTorrent[]>([]);
const catalogPlatforms = ref<MinervaCatalogItem[]>([]);
const catalogFilter = ref<string>("");
const selectedCatalogPath = ref<string>("");
const catalogLoading = ref(false);
const syncingPlatform = ref(false);

const platforms = ref<string[]>([]);
const selectedTorrentId = ref<string>("");
const selectedPlatform = ref<string>(props.lockedPlatform ?? "");
const customPlatform = ref<string>("");
const downloadedSet = ref<Set<string>>(new Set());

const torrentUrl = ref<string>("");
const importing = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

const searchQuery = ref<string>("");
const selectedRegion = ref<string>("");
const viewMode = ref<"grid" | "list">("grid");
const currentPage = ref(1);
const searching = ref(false);
const searchTotal = ref(0);
const searchResults = ref<MinervaFile[]>([]);
const brokenCovers = ref<Record<string, boolean>>({});

const tasks = ref<MinervaTask[]>([]);
const aria2Connected = ref(true);
let pollTimer: ReturnType<typeof setInterval> | null = null;

const activePlatform = computed(() => {
  if (props.lockedPlatform) return props.lockedPlatform;
  return customPlatform.value.trim() || selectedPlatform.value.trim();
});

const totalPages = computed(() =>
  Math.max(1, Math.ceil(searchTotal.value / PAGE_SIZE)),
);

const hasActiveTasks = computed(() =>
  tasks.value.some((t) => t.status === "downloading"),
);

const filteredCatalog = computed(() => {
  const q = catalogFilter.value.trim().toLowerCase();
  if (!q) return catalogPlatforms.value;
  return catalogPlatforms.value.filter(
    (c) =>
      c.name.toLowerCase().includes(q) ||
      c.group_name.toLowerCase().includes(q),
  );
});

const platformCatalogMatches = computed(() => {
  const hint = props.platformHint || props.lockedPlatform || "";
  const targetName = matchCatalogName(hint);
  if (!targetName) return [];
  const prefix = targetName.toLowerCase();
  return catalogPlatforms.value.filter((c) => {
    const low = c.name.toLowerCase();
    return low === prefix || low.startsWith(`${prefix} (`);
  });
});

function syncedTorrentForCatalog(c: MinervaCatalogItem): MinervaTorrent | undefined {
  return torrents.value.find(
    (t) => t.name.toLowerCase() === c.name.toLowerCase(),
  );
}

function isDownloaded(fileName: string): boolean {
  return downloadedSet.value.has(fileName);
}

function coverUrl(item: MinervaFile): string {
  const params = new URLSearchParams({
    name: item.file_name,
    torrent_name: item.torrent_name,
    platform_folder: activePlatform.value,
  });
  return `/api/minerva/cover?${params.toString()}`;
}

function coverKey(item: MinervaFile): string {
  return `${item.torrent_id}-${item.file_index}`;
}

function markCoverBroken(item: MinervaFile) {
  brokenCovers.value = { ...brokenCovers.value, [coverKey(item)]: true };
}

function matchCatalogName(hint: string): string | null {
  const low = hint.toLowerCase().trim();
  for (const [keys, targetName] of PLATFORM_CATALOG_MAP) {
    if (keys.some((k) => low === k || low.includes(k))) {
      return targetName;
    }
  }
  return null;
}

function guessPlatformFromTorrent(name: string) {
  if (props.lockedPlatform) return;
  const low = name.toLowerCase();
  const hints: Array<[string[], string[]]> = [
    [["game boy advance", "gba"], ["GBA"]],
    [["game boy color", "gbc"], ["GBC"]],
    [["game boy"], ["GB"]],
    [["super nintendo", "super famicom", "snes"], ["SFC", "SNES"]],
    [["nintendo entertainment system", "famicom"], ["FC", "NES"]],
    [["nintendo 64", "n64"], ["N64"]],
    [["nintendo 3ds", "3ds"], ["3DS"]],
    [["nintendo ds", "nds"], ["NDS"]],
    [["playstation portable", "psp"], ["PSP"]],
    [["playstation 2", "ps2"], ["PS2"]],
    [["playstation", "psx", "ps1"], ["PS1"]],
    [["mega drive", "genesis"], ["MD"]],
    [["game gear"], ["GG"]],
    [["wii u"], ["WII U", "WIIU"]],
  ];
  for (const [kws, candidates] of hints) {
    if (kws.some((k) => low.includes(k))) {
      const matched = platforms.value.find((p) =>
        candidates.some((c) => p.toUpperCase() === c),
      );
      if (matched) {
        selectedPlatform.value = matched;
        customPlatform.value = "";
        return;
      }
    }
  }
}

function formatEta(seconds: number | null): string {
  if (seconds === null || seconds <= 0) return "--";
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  if (m < 60) return `${m}m ${s}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

async function loadDownloaded() {
  if (!activePlatform.value) {
    downloadedSet.value = new Set();
    return;
  }
  try {
    const { data } = await api.get<{ files: string[] }>("/minerva/downloaded", {
      params: { platform_folder: activePlatform.value },
    });
    downloadedSet.value = new Set(data.files);
  } catch {
    downloadedSet.value = new Set();
  }
}

async function loadTorrents() {
  const { data } = await api.get<{ torrents: MinervaTorrent[] }>(
    "/minerva/torrents",
  );
  torrents.value = data.torrents;
}

async function loadPlatforms() {
  const { data } = await api.get<{ platforms: string[] }>(
    "/minerva/platforms",
  );
  platforms.value = data.platforms;
  if (!props.lockedPlatform && !selectedPlatform.value && data.platforms.length > 0) {
    selectedPlatform.value = data.platforms[0] ?? "";
  }
}

async function loadCatalog(refresh = false) {
  catalogLoading.value = true;
  try {
    const { data } = await api.get<{ platforms: MinervaCatalogItem[] }>(
      "/minerva/catalog",
      { params: { refresh: refresh ? true : undefined } },
    );
    catalogPlatforms.value = data.platforms;
    if (!selectedCatalogPath.value && data.platforms.length > 0) {
      const targetName =
        matchCatalogName(props.platformHint || props.lockedPlatform || "") ||
        "Nintendo - Game Boy Advance";
      const matched = data.platforms.find(
        (p) => p.name.toLowerCase() === targetName.toLowerCase(),
      );
      selectedCatalogPath.value = (matched ?? data.platforms[0])?.path ?? "";
    }
  } catch {
    snackbar.error("載入 Minerva 線上平台清單失敗");
  } finally {
    catalogLoading.value = false;
  }
}

async function handleSyncCatalog(item?: MinervaCatalogItem) {
  const target =
    item ??
    catalogPlatforms.value.find((p) => p.path === selectedCatalogPath.value);
  if (!target) return;
  syncingPlatform.value = true;
  try {
    const { data } = await api.post<MinervaTorrent>("/minerva/catalog/sync", {
      path: target.path,
      name: target.name,
    });
    snackbar.success(
      `已從 Minerva 載入「${data.name}」（共 ${data.file_count.toLocaleString()} 款遊戲）`,
    );
    await loadTorrents();
    selectedTorrentId.value = data.id;
    guessPlatformFromTorrent(data.name);
    await runSearch(1);
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "同步 Minerva 平台失敗");
  } finally {
    syncingPlatform.value = false;
  }
}

function quickPickCatalog(keyword: string) {
  const found = catalogPlatforms.value.find(
    (p) => p.name.toLowerCase() === keyword.toLowerCase(),
  );
  if (found) {
    selectedCatalogPath.value = found.path;
    void handleSyncCatalog(found);
  } else {
    catalogFilter.value = keyword;
  }
}

async function loadTasks() {
  try {
    const prevDownloading = new Set(
      tasks.value.filter((t) => t.status === "downloading").map((t) => t.gid),
    );
    const { data } = await api.get<{
      aria2_connected: boolean;
      tasks: MinervaTask[];
    }>("/minerva/tasks");
    aria2Connected.value = data.aria2_connected;
    tasks.value = data.tasks;

    let anyDone = false;
    for (const t of data.tasks) {
      if (prevDownloading.has(t.gid) && t.status === "completed") {
        anyDone = true;
        snackbar.success(
          `已完成下載並匯入 ${t.platform_folder}/${t.file_name}`,
        );
      }
    }
    if (anyDone) {
      await loadDownloaded();
    }
  } catch {
    // ignore transient poll failures
  }
}

function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(() => {
    void loadTasks();
  }, 2000);
}

async function handleTorrentFileChange(ev: Event) {
  const target = ev.target as HTMLInputElement;
  const file = target.files?.[0];
  if (!file) return;

  importing.value = true;
  try {
    const form = new FormData();
    form.append("file", file);
    const { data } = await api.post<MinervaTorrent>(
      "/minerva/torrents/upload",
      form,
    );
    snackbar.success(
      `已匯入種子「${data.name}」（共 ${data.file_count} 個檔案）`,
    );
    await loadTorrents();
    selectedTorrentId.value = data.id;
    guessPlatformFromTorrent(data.name);
    await runSearch(1);
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "匯入 .torrent 失敗");
  } finally {
    importing.value = false;
    if (fileInput.value) fileInput.value.value = "";
  }
}

async function handleFetchUrl() {
  const url = torrentUrl.value.trim();
  if (!url) return;
  importing.value = true;
  try {
    const { data } = await api.post<MinervaTorrent>("/minerva/torrents/fetch", {
      url,
    });
    snackbar.success(
      `已抓取並索引「${data.name}」（共 ${data.file_count} 個檔案）`,
    );
    torrentUrl.value = "";
    await loadTorrents();
    selectedTorrentId.value = data.id;
    guessPlatformFromTorrent(data.name);
    await runSearch(1);
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "抓取 .torrent URL 失敗");
  } finally {
    importing.value = false;
  }
}

async function handleDeleteTorrent(id: string) {
  try {
    await api.delete(`/minerva/torrents/${id}`);
    if (selectedTorrentId.value === id) selectedTorrentId.value = "";
    await loadTorrents();
    await runSearch(1);
    snackbar.success("已移除索引");
  } catch {
    snackbar.error("刪除索引失敗");
  }
}

async function runSearch(page = 1) {
  currentPage.value = page;
  searching.value = true;
  brokenCovers.value = {};
  try {
    const { data } = await api.get<{ total: number; items: MinervaFile[] }>(
      "/minerva/search",
      {
        params: {
          q: searchQuery.value,
          torrent_id: selectedTorrentId.value || undefined,
          region: selectedRegion.value || undefined,
          limit: PAGE_SIZE,
          offset: (page - 1) * PAGE_SIZE,
        },
      },
    );
    searchTotal.value = data.total;
    searchResults.value = data.items;
  } catch {
    snackbar.error("搜尋 Minerva 索引失敗");
  } finally {
    searching.value = false;
  }
}

function selectTorrent(t: MinervaTorrent) {
  if (selectedTorrentId.value === t.id) {
    selectedTorrentId.value = "";
  } else {
    selectedTorrentId.value = t.id;
    guessPlatformFromTorrent(t.name);
  }
  void runSearch(1);
}

async function handleDownload(item: MinervaFile) {
  if (!activePlatform.value) {
    snackbar.error("請先選擇或輸入目標 RomM 平台資料夾");
    return;
  }
  try {
    await api.post("/minerva/download", {
      torrent_id: item.torrent_id,
      file_index: item.file_index,
      platform_folder: activePlatform.value,
    });
    snackbar.success(`已加入 Aria2 下載：${item.file_name}`);
    await loadTasks();
    startPolling();
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "加入下載任務失敗");
  }
}

async function handleCancelTask(gid: string) {
  try {
    await api.delete(`/minerva/tasks/${gid}`);
    await loadTasks();
    snackbar.success("已移除任務");
  } catch {
    snackbar.error("取消任務失敗");
  }
}

async function initForPlatformContext() {
  const hint = props.platformHint || props.lockedPlatform || "";
  if (!hint) return;
  const targetName = matchCatalogName(hint);
  if (!targetName) return;

  const existing = torrents.value.find(
    (t) => t.name.toLowerCase() === targetName.toLowerCase(),
  );
  if (existing) {
    selectedTorrentId.value = existing.id;
    await runSearch(1);
    return;
  }

  const catalogMatch = catalogPlatforms.value.find(
    (c) => c.name.toLowerCase() === targetName.toLowerCase(),
  );
  if (catalogMatch) {
    await handleSyncCatalog(catalogMatch);
  }
}

watch(activePlatform, () => {
  void loadDownloaded();
});

onMounted(async () => {
  await Promise.all([
    loadTorrents(),
    loadPlatforms(),
    loadTasks(),
    loadCatalog(),
    loadDownloaded(),
  ]);
  if (hasActiveTasks.value) {
    startPolling();
  }
  if (props.lockedPlatform || props.platformHint) {
    await initForPlatformContext();
  } else if (torrents.value.length > 0) {
    await runSearch(1);
  }
});

onUnmounted(() => {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
});
</script>

<template>
  <div class="r-minerva">
    <header class="r-minerva__header">
      <div>
        <h1 class="r-minerva__title">
          {{ lockedPlatform ? `${lockedPlatform} · Minerva BT 雲端遊戲庫` : "Minerva BT 單檔按需下載" }}
        </h1>
        <p class="r-minerva__subtitle">
          直接連結 Minerva Archive 瀏覽封面牆，有需要再透過 Aria2 單檔 BT 下載進 RomM（零做種、不佔空間）。
        </p>
      </div>
      <RChip
        :color="aria2Connected ? 'success' : 'warning'"
        size="sm"
      >
        {{ aria2Connected ? "Aria2 引擎待命中" : "Aria2 將於首次下載時自動啟動" }}
      </RChip>
    </header>

    <!-- 1. Minerva 線上平台與種子庫（僅在獨立頁面顯示，在平台內頁隱藏） -->
    <section v-if="!lockedPlatform" class="r-minerva__card">
      <div class="r-minerva__card-head">
        <h2>1. 選擇 Minerva Archive 平台（免找種子）</h2>
        <RButton
          variant="text"
          size="sm"
          :disabled="catalogLoading"
          @click="loadCatalog(true)"
        >
          <RIcon name="mdi-refresh" />
          {{ catalogLoading ? "更新目錄中..." : "更新線上目錄" }}
        </RButton>
      </div>

      <div v-if="!lockedPlatform" class="r-minerva__regions">
        <button
          v-for="qp in [
            { label: 'GBA', q: 'Nintendo - Game Boy Advance' },
            { label: 'SFC / SNES', q: 'Nintendo - Super Nintendo Entertainment System' },
            { label: 'FC / NES', q: 'Nintendo - Nintendo Entertainment System' },
            { label: 'NDS', q: 'Nintendo - Nintendo DS' },
            { label: 'N64', q: 'Nintendo - Nintendo 64' },
            { label: 'PS1', q: 'Sony - PlayStation' },
            { label: 'PSP', q: 'Sony - PlayStation Portable' },
          ]"
          :key="qp.label"
          type="button"
          class="r-minerva__region-pill"
          :disabled="syncingPlatform || catalogLoading"
          @click="quickPickCatalog(qp.q)"
        >
          一鍵載入 {{ qp.label }}
        </button>
      </div>

      <div class="r-minerva__row">
        <input
          v-model="catalogFilter"
          type="text"
          class="r-minerva__input r-minerva__input--sm"
          placeholder="篩選平台名稱..."
        />
        <select v-model="selectedCatalogPath" class="r-minerva__select r-minerva__select--grow">
          <option
            v-for="c in filteredCatalog"
            :key="c.path"
            :value="c.path"
          >
            [{{ c.group_name }}] {{ c.name }} ({{ c.size_text }})
          </option>
        </select>
        <RButton
          variant="primary"
          size="sm"
          :disabled="syncingPlatform || !selectedCatalogPath"
          @click="handleSyncCatalog()"
        >
          <RIcon name="mdi-cloud-download-outline" />
          {{ syncingPlatform ? "載入遊戲清單中..." : "載入此平台遊戲庫" }}
        </RButton>
      </div>

      <details class="r-minerva__details">
        <summary>進階：手動上傳或抓取 .torrent 檔</summary>
        <div class="r-minerva__details-body">
          <input
            ref="fileInput"
            type="file"
            accept=".torrent"
            class="r-minerva__hidden-input"
            @change="handleTorrentFileChange"
          />
          <form class="r-minerva__row" @submit.prevent="handleFetchUrl">
            <RButton
              type="button"
              variant="tonal"
              size="sm"
              :disabled="importing"
              @click="fileInput?.click()"
            >
              <RIcon name="mdi-file-upload-outline" />
              上傳 .torrent 檔
            </RButton>
            <input
              v-model="torrentUrl"
              type="url"
              class="r-minerva__input"
              placeholder="或貼上 .torrent 下載網址"
            />
            <RButton type="submit" variant="primary" size="sm" :disabled="importing || !torrentUrl.trim()">
              {{ importing ? "匯入中..." : "抓取並建立索引" }}
            </RButton>
          </form>
        </div>
      </details>

      <div v-if="torrents.length > 0" class="r-minerva__torrents">
        <div
          v-for="t in torrents"
          :key="t.id"
          class="r-minerva__torrent-pill"
          :class="{ 'is-selected': selectedTorrentId === t.id }"
          @click="selectTorrent(t)"
        >
          <span class="r-minerva__torrent-name">{{ t.name }}</span>
          <span class="r-minerva__torrent-meta">
            {{ t.file_count.toLocaleString() }} 款 · {{ formatBytes(t.total_size) }}
          </span>
          <button
            type="button"
            class="r-minerva__icon-btn"
            title="移除索引"
            @click.stop="handleDeleteTorrent(t.id)"
          >
            <RIcon name="mdi-close" />
          </button>
        </div>
      </div>
      <p v-else class="r-minerva__empty">
        {{ syncingPlatform ? "正在從 Minerva 載入遊戲清單，請稍候..." : "請選擇上方平台並點「載入此平台遊戲庫」，即可瀏覽封面牆。" }}
      </p>
    </section>

    <!-- 1b. 單一平台內頁：僅列出屬於該模擬器平台的所有清單（含分支包） -->
    <section
      v-else-if="platformCatalogMatches.length > 0"
      class="r-minerva__card"
    >
      <div class="r-minerva__card-head">
        <h2>1. {{ lockedPlatform }} 可用的 Minerva 清單（共 {{ platformCatalogMatches.length }} 組）</h2>
      </div>
      <div class="r-minerva__torrents">
        <button
          v-for="c in platformCatalogMatches"
          :key="c.path"
          type="button"
          class="r-minerva__torrent-pill"
          :class="{
            'is-selected':
              syncedTorrentForCatalog(c)?.id === selectedTorrentId,
          }"
          :disabled="syncingPlatform"
          @click="
            syncedTorrentForCatalog(c)
              ? selectTorrent(syncedTorrentForCatalog(c)!)
              : handleSyncCatalog(c)
          "
        >
          <span class="r-minerva__torrent-name">{{ c.name }}</span>
          <span class="r-minerva__torrent-meta">
            <template v-if="syncedTorrentForCatalog(c)">
              {{ syncedTorrentForCatalog(c)!.file_count.toLocaleString() }} 款
            </template>
            <template v-else>
              + 點此載入 ({{ c.size_text }})
            </template>
          </span>
        </button>
      </div>
    </section>

    <!-- 2. 瀏覽封面牆 / 搜尋與單檔下載 -->
    <section class="r-minerva__card">
      <div class="r-minerva__card-head">
        <h2>2. 瀏覽遊戲封面與下載</h2>
        <div class="r-minerva__platform-picker">
          <template v-if="!lockedPlatform">
            <label class="r-minerva__label">目標資料夾：</label>
            <select v-model="selectedPlatform" class="r-minerva__select">
              <option v-for="p in platforms" :key="p" :value="p">
                {{ p }}
              </option>
            </select>
            <input
              v-model="customPlatform"
              type="text"
              class="r-minerva__input r-minerva__input--sm"
              placeholder="或自訂（如 PS2）"
            />
          </template>
          <div class="r-minerva__view-toggle">
            <RButton
              :variant="viewMode === 'grid' ? 'primary' : 'text'"
              size="sm"
              @click="viewMode = 'grid'"
            >
              <RIcon name="mdi-view-grid-outline" />
              封面牆
            </RButton>
            <RButton
              :variant="viewMode === 'list' ? 'primary' : 'text'"
              size="sm"
              @click="viewMode = 'list'"
            >
              <RIcon name="mdi-format-list-bulleted" />
              清單
            </RButton>
          </div>
        </div>
      </div>

      <form class="r-minerva__row" @submit.prevent="runSearch(1)">
        <input
          v-model="searchQuery"
          type="text"
          class="r-minerva__input"
          placeholder="留空可直接逛全部遊戲，或輸入關鍵字（如 zelda minish）"
        />
        <RButton type="submit" variant="primary" size="sm" :disabled="searching">
          <RIcon name="mdi-magnify" />
          {{ searching ? "載入中..." : "搜尋 / 瀏覽" }}
        </RButton>
      </form>

      <div class="r-minerva__regions">
        <button
          v-for="r in REGIONS"
          :key="r.key"
          type="button"
          class="r-minerva__region-pill"
          :class="{ 'is-selected': selectedRegion === r.key }"
          @click="
            selectedRegion = r.key;
            runSearch(1);
          "
        >
          {{ r.label }}
        </button>
      </div>

      <div v-if="searchResults.length > 0" class="r-minerva__results">
        <div class="r-minerva__results-bar">
          <span class="r-minerva__results-meta">
            第 {{ currentPage }} / {{ totalPages }} 頁 · 共 {{ searchTotal.toLocaleString() }} 款
          </span>
          <div class="r-minerva__pager">
            <RButton
              variant="text"
              size="sm"
              :disabled="currentPage <= 1 || searching"
              @click="runSearch(currentPage - 1)"
            >
              上一頁
            </RButton>
            <RButton
              variant="text"
              size="sm"
              :disabled="currentPage >= totalPages || searching"
              @click="runSearch(currentPage + 1)"
            >
              下一頁
            </RButton>
          </div>
        </div>

        <!-- 封面牆模式 -->
        <div v-if="viewMode === 'grid'" class="r-minerva__grid">
          <article
            v-for="item in searchResults"
            :key="coverKey(item)"
            class="r-minerva__game-card"
          >
            <div class="r-minerva__cover-box">
              <img
                v-if="!brokenCovers[coverKey(item)]"
                :src="coverUrl(item)"
                :alt="item.file_name"
                loading="lazy"
                class="r-minerva__cover-img"
                @error="markCoverBroken(item)"
              />
              <div v-else class="r-minerva__cover-fallback">
                <RIcon name="mdi-gamepad-variant-outline" />
                <span>無封面圖</span>
              </div>
              <span v-if="isDownloaded(item.file_name)" class="r-minerva__owned-badge">
                已下載
              </span>
            </div>
            <div class="r-minerva__game-body">
              <div class="r-minerva__game-title" :title="item.file_name">
                {{ item.file_name }}
              </div>
              <div class="r-minerva__game-meta">
                {{ formatBytes(item.size) }}
              </div>
              <RButton
                :variant="isDownloaded(item.file_name) ? 'text' : 'tonal'"
                size="sm"
                class="r-minerva__game-dl"
                @click="handleDownload(item)"
              >
                <RIcon :name="isDownloaded(item.file_name) ? 'mdi-check-circle-outline' : 'mdi-download'" />
                {{ isDownloaded(item.file_name) ? "已存在（重新下載）" : `BT 下載到 ${activePlatform || "RomM"}` }}
              </RButton>
            </div>
          </article>
        </div>

        <!-- 清單模式 -->
        <template v-else>
          <div
            v-for="item in searchResults"
            :key="coverKey(item)"
            class="r-minerva__result-row"
          >
            <div class="r-minerva__result-info">
              <div class="r-minerva__result-name">
                {{ item.file_name }}
                <RChip v-if="isDownloaded(item.file_name)" color="success" size="sm">已下載</RChip>
              </div>
              <div class="r-minerva__result-sub">
                #{{ item.file_index }} · {{ formatBytes(item.size) }} · {{ item.torrent_name }}
              </div>
            </div>
            <RButton
              variant="tonal"
              size="sm"
              @click="handleDownload(item)"
            >
              <RIcon name="mdi-download" />
              BT 下載到 {{ activePlatform || "RomM" }}
            </RButton>
          </div>
        </template>

        <div class="r-minerva__results-bar">
          <span class="r-minerva__results-meta">
            第 {{ currentPage }} / {{ totalPages }} 頁
          </span>
          <div class="r-minerva__pager">
            <RButton
              variant="text"
              size="sm"
              :disabled="currentPage <= 1 || searching"
              @click="runSearch(currentPage - 1)"
            >
              上一頁
            </RButton>
            <RButton
              variant="text"
              size="sm"
              :disabled="currentPage >= totalPages || searching"
              @click="runSearch(currentPage + 1)"
            >
              下一頁
            </RButton>
          </div>
        </div>
      </div>
      <p v-else-if="torrents.length > 0" class="r-minerva__empty">
        找不到符合條件的遊戲，可清除關鍵字或切換地區試試。
      </p>
    </section>

    <!-- 3. 即時下載進度 -->
    <section class="r-minerva__card">
      <div class="r-minerva__card-head">
        <h2>3. Aria2 即時下載進度</h2>
        <RButton variant="text" size="sm" @click="loadTasks">
          <RIcon name="mdi-refresh" />
          重新整理
        </RButton>
      </div>

      <div v-if="tasks.length > 0" class="r-minerva__tasks">
        <div v-for="task in tasks" :key="task.gid" class="r-minerva__task">
          <div class="r-minerva__task-top">
            <div>
              <div class="r-minerva__result-name">{{ task.file_name }}</div>
              <div class="r-minerva__result-sub">
                目標：roms/{{ task.platform_folder }}/ ·
                {{ formatBytes(task.completed_length) }} / {{ formatBytes(task.total_length) }}
                <template v-if="task.status === 'downloading'">
                  · {{ formatBytes(task.download_speed) }}/s · Peers: {{ task.connections }} (Seeds: {{ task.num_seeders }}) · 剩餘 {{ formatEta(task.eta_seconds) }}
                </template>
              </div>
              <div v-if="task.error" class="r-minerva__task-error">
                {{ task.error }}
              </div>
            </div>
            <div class="r-minerva__task-actions">
              <RChip
                :color="
                  task.status === 'completed'
                    ? 'success'
                    : task.status === 'error'
                      ? 'error'
                      : 'primary'
                "
                size="sm"
              >
                {{
                  task.status === "completed"
                    ? "已入庫"
                    : task.status === "error"
                      ? "失敗"
                      : `${task.progress_pct}%`
                }}
              </RChip>
              <button
                type="button"
                class="r-minerva__icon-btn"
                title="取消 / 移除"
                @click="handleCancelTask(task.gid)"
              >
                <RIcon name="mdi-delete-outline" />
              </button>
            </div>
          </div>
          <div class="r-minerva__progress-track">
            <div
              class="r-minerva__progress-bar"
              :class="{ 'is-done': task.status === 'completed' }"
              :style="{ width: `${Math.min(100, Math.max(0, task.progress_pct))}%` }"
            />
          </div>
        </div>
      </div>
      <p v-else class="r-minerva__empty">
        目前沒有進行中或近期的下載任務。
      </p>
    </section>
  </div>
</template>

<style scoped>
.r-minerva {
  display: flex;
  flex-direction: column;
  gap: 1.25rem;
  max-width: 1200px;
  padding: 1rem 0;
}

.r-minerva__header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
  flex-wrap: wrap;
}

.r-minerva__title {
  margin: 0;
  font-size: 1.5rem;
  font-weight: 700;
}

.r-minerva__subtitle {
  margin: 0.35rem 0 0;
  opacity: 0.78;
  font-size: 0.9rem;
}

.r-minerva__card {
  background: var(--romm-surface, rgba(255, 255, 255, 0.04));
  border: 1px solid var(--romm-border, rgba(255, 255, 255, 0.1));
  border-radius: 12px;
  padding: 1rem 1.25rem;
  display: flex;
  flex-direction: column;
  gap: 0.85rem;
}

.r-minerva__card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  flex-wrap: wrap;
}

.r-minerva__card-head h2 {
  margin: 0;
  font-size: 1.05rem;
  font-weight: 600;
}

.r-minerva__hidden-input {
  display: none;
}

.r-minerva__row {
  display: flex;
  gap: 0.6rem;
  align-items: center;
  flex-wrap: wrap;
}

.r-minerva__input,
.r-minerva__select {
  flex: 1;
  min-width: 220px;
  padding: 0.55rem 0.75rem;
  border-radius: 8px;
  border: 1px solid var(--romm-border, rgba(255, 255, 255, 0.16));
  background: rgba(0, 0, 0, 0.25);
  color: inherit;
  font-size: 0.9rem;
}

.r-minerva__input--sm {
  flex: 0 0 150px;
  min-width: 120px;
}

.r-minerva__select {
  flex: 0 0 auto;
  min-width: 110px;
}

.r-minerva__select--grow {
  flex: 1;
  min-width: 240px;
}

.r-minerva__details {
  font-size: 0.85rem;
  opacity: 0.85;
}

.r-minerva__details summary {
  cursor: pointer;
  user-select: none;
}

.r-minerva__details-body {
  margin-top: 0.6rem;
}

.r-minerva__platform-picker {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
}

.r-minerva__view-toggle {
  display: inline-flex;
  gap: 0.25rem;
}

.r-minerva__label {
  font-size: 0.85rem;
  opacity: 0.8;
}

.r-minerva__torrents,
.r-minerva__regions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}

.r-minerva__torrent-pill,
.r-minerva__region-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.38rem 0.7rem;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.04);
  color: inherit;
  cursor: pointer;
  font-size: 0.82rem;
}

.r-minerva__torrent-pill.is-selected,
.r-minerva__region-pill.is-selected {
  border-color: var(--romm-accent, #7c5cff);
  background: rgba(124, 92, 255, 0.22);
}

.r-minerva__torrent-name {
  font-weight: 600;
}

.r-minerva__torrent-meta {
  opacity: 0.7;
}

.r-minerva__icon-btn {
  background: transparent;
  border: none;
  color: inherit;
  opacity: 0.7;
  cursor: pointer;
  padding: 0.15rem;
  display: inline-flex;
  align-items: center;
}

.r-minerva__icon-btn:hover {
  opacity: 1;
}

.r-minerva__results {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.r-minerva__results-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
}

.r-minerva__results-meta {
  font-size: 0.82rem;
  opacity: 0.75;
}

.r-minerva__pager {
  display: flex;
  gap: 0.25rem;
}

.r-minerva__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 0.9rem;
}

.r-minerva__game-card {
  display: flex;
  flex-direction: column;
  border-radius: 10px;
  overflow: hidden;
  border: 1px solid rgba(255, 255, 255, 0.1);
  background: rgba(255, 255, 255, 0.03);
}

.r-minerva__cover-box {
  position: relative;
  aspect-ratio: 1 / 1;
  background: rgba(0, 0, 0, 0.35);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}

.r-minerva__owned-badge {
  position: absolute;
  top: 6px;
  right: 6px;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 0.7rem;
  font-weight: 600;
  background: rgba(56, 211, 153, 0.92);
  color: #0b1a12;
}

.r-minerva__cover-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.r-minerva__cover-fallback {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.35rem;
  opacity: 0.45;
  font-size: 0.8rem;
}

.r-minerva__game-body {
  padding: 0.65rem;
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
  flex: 1;
}

.r-minerva__game-title {
  font-size: 0.84rem;
  font-weight: 600;
  line-height: 1.3;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.r-minerva__game-meta {
  font-size: 0.75rem;
  opacity: 0.68;
  margin-top: auto;
}

.r-minerva__game-dl {
  width: 100%;
}

.r-minerva__result-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  padding: 0.6rem 0.75rem;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.03);
}

.r-minerva__result-info {
  min-width: 0;
}

.r-minerva__result-name {
  font-weight: 600;
  font-size: 0.92rem;
  word-break: break-word;
  display: flex;
  align-items: center;
  gap: 0.4rem;
}

.r-minerva__result-sub {
  font-size: 0.78rem;
  opacity: 0.72;
  margin-top: 0.15rem;
}

.r-minerva__tasks {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.r-minerva__task {
  padding: 0.75rem;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.03);
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.r-minerva__task-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 0.75rem;
}

.r-minerva__task-actions {
  display: flex;
  align-items: center;
  gap: 0.4rem;
}

.r-minerva__task-error {
  color: #ff6b6b;
  font-size: 0.8rem;
  margin-top: 0.25rem;
}

.r-minerva__progress-track {
  width: 100%;
  height: 6px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.1);
  overflow: hidden;
}

.r-minerva__progress-bar {
  height: 100%;
  background: var(--romm-accent, #7c5cff);
  transition: width 0.3s ease;
}

.r-minerva__progress-bar.is-done {
  background: #38d399;
}

.r-minerva__empty {
  margin: 0;
  opacity: 0.65;
  font-size: 0.88rem;
}
</style>
