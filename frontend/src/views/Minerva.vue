<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RChip, RIcon } from "@/lib";
import api from "@/services/api";
import { formatBytes } from "@/utils";

interface MinervaTorrent {
  id: string;
  name: string;
  info_hash: string;
  file_count: number;
  total_size: number;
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

const snackbar = useSnackbar();

const torrents = ref<MinervaTorrent[]>([]);
const platforms = ref<string[]>([]);
const selectedTorrentId = ref<string>("");
const selectedPlatform = ref<string>("");
const customPlatform = ref<string>("");

const torrentUrl = ref<string>("");
const importing = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

const searchQuery = ref<string>("");
const searching = ref(false);
const searchTotal = ref(0);
const searchResults = ref<MinervaFile[]>([]);

const tasks = ref<MinervaTask[]>([]);
const aria2Connected = ref(true);
let pollTimer: ReturnType<typeof setInterval> | null = null;

const activePlatform = computed(() => {
  return customPlatform.value.trim() || selectedPlatform.value.trim();
});

const hasActiveTasks = computed(() =>
  tasks.value.some((t) => t.status === "downloading"),
);

function formatEta(seconds: number | null): string {
  if (seconds === null || seconds <= 0) return "--";
  if (seconds < 60) return `${seconds}s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  if (m < 60) return `${m}m ${s}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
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
  if (!selectedPlatform.value && data.platforms.length > 0) {
    selectedPlatform.value = data.platforms[0] ?? "";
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

    for (const t of data.tasks) {
      if (prevDownloading.has(t.gid) && t.status === "completed") {
        snackbar.success(
          `已完成下載並匯入 ${t.platform_folder}/${t.file_name}`,
        );
      }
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
    await runSearch();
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
    await runSearch();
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
    await runSearch();
    snackbar.success("已移除種子索引");
  } catch {
    snackbar.error("刪除種子索引失敗");
  }
}

async function runSearch() {
  searching.value = true;
  try {
    const { data } = await api.get<{ total: number; items: MinervaFile[] }>(
      "/minerva/search",
      {
        params: {
          q: searchQuery.value,
          torrent_id: selectedTorrentId.value || undefined,
          limit: 50,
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

onMounted(async () => {
  await Promise.all([loadTorrents(), loadPlatforms(), loadTasks()]);
  if (hasActiveTasks.value) {
    startPolling();
  }
  if (torrents.value.length > 0) {
    await runSearch();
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
        <h1 class="r-minerva__title">Minerva BT 單檔按需下載</h1>
        <p class="r-minerva__subtitle">
          匯入 Minerva Archive 的 .torrent 種子包後，可搜尋並透過內建 Aria2
          僅下載單一款遊戲，完成後自動移入 RomM 遊戲庫並觸發掃描入庫（零做種不吵硬碟）。
        </p>
      </div>
      <RChip
        :color="aria2Connected ? 'success' : 'warning'"
        size="sm"
      >
        {{ aria2Connected ? "Aria2 引擎待命中" : "Aria2 將於首次下載時自動啟動" }}
      </RChip>
    </header>

    <!-- 1. 種子包管理 -->
    <section class="r-minerva__card">
      <div class="r-minerva__card-head">
        <h2>1. Minerva 種子索引庫</h2>
        <div class="r-minerva__import-actions">
          <input
            ref="fileInput"
            type="file"
            accept=".torrent"
            class="r-minerva__hidden-input"
            @change="handleTorrentFileChange"
          />
          <RButton
            variant="tonal"
            size="sm"
            :disabled="importing"
            @click="fileInput?.click()"
          >
            <RIcon name="mdi-file-upload-outline" />
            上傳 .torrent 檔
          </RButton>
        </div>
      </div>

      <form class="r-minerva__row" @submit.prevent="handleFetchUrl">
        <input
          v-model="torrentUrl"
          type="url"
          class="r-minerva__input"
          placeholder="或貼上 .torrent 下載網址（例如 https://minerva-archive.org/.../*.torrent）"
        />
        <RButton type="submit" variant="primary" size="sm" :disabled="importing || !torrentUrl.trim()">
          {{ importing ? "匯入中..." : "抓取並建立索引" }}
        </RButton>
      </form>

      <div v-if="torrents.length > 0" class="r-minerva__torrents">
        <div
          v-for="t in torrents"
          :key="t.id"
          class="r-minerva__torrent-pill"
          :class="{ 'is-selected': selectedTorrentId === t.id }"
          @click="
            selectedTorrentId = selectedTorrentId === t.id ? '' : t.id;
            runSearch();
          "
        >
          <span class="r-minerva__torrent-name">{{ t.name }}</span>
          <span class="r-minerva__torrent-meta">
            {{ t.file_count.toLocaleString() }} 檔 · {{ formatBytes(t.total_size) }}
          </span>
          <button
            type="button"
            class="r-minerva__icon-btn"
            title="移除種子索引"
            @click.stop="handleDeleteTorrent(t.id)"
          >
            <RIcon name="mdi-close" />
          </button>
        </div>
      </div>
      <p v-else class="r-minerva__empty">
        尚未匯入任何 .torrent 種子檔。請先上傳或貼上網址匯入。
      </p>
    </section>

    <!-- 2. 搜尋與單檔下載 -->
    <section class="r-minerva__card">
      <div class="r-minerva__card-head">
        <h2>2. 搜尋遊戲並下載到 RomM</h2>
        <div class="r-minerva__platform-picker">
          <label class="r-minerva__label">目標平台資料夾：</label>
          <select v-model="selectedPlatform" class="r-minerva__select">
            <option v-for="p in platforms" :key="p" :value="p">
              {{ p }}
            </option>
          </select>
          <input
            v-model="customPlatform"
            type="text"
            class="r-minerva__input r-minerva__input--sm"
            placeholder="或自訂資料夾（如 PS2）"
          />
        </div>
      </div>

      <form class="r-minerva__row" @submit.prevent="runSearch">
        <input
          v-model="searchQuery"
          type="text"
          class="r-minerva__input"
          placeholder="輸入遊戲關鍵字（支援多關鍵字，例如：zelda minish、mario kart usa）"
        />
        <RButton type="submit" variant="primary" size="sm" :disabled="searching">
          <RIcon name="mdi-magnify" />
          {{ searching ? "搜尋中..." : "搜尋" }}
        </RButton>
      </form>

      <div v-if="searchResults.length > 0" class="r-minerva__results">
        <div class="r-minerva__results-meta">
          顯示 {{ searchResults.length }} / 共 {{ searchTotal.toLocaleString() }} 筆符合結果
        </div>
        <div
          v-for="item in searchResults"
          :key="`${item.torrent_id}-${item.file_index}`"
          class="r-minerva__result-row"
        >
          <div class="r-minerva__result-info">
            <div class="r-minerva__result-name">{{ item.file_name }}</div>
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
      </div>
      <p v-else-if="torrents.length > 0" class="r-minerva__empty">
        輸入關鍵字搜尋種子包內的單一遊戲。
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
  max-width: 1100px;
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
  flex: 0 0 180px;
  min-width: 140px;
}

.r-minerva__select {
  flex: 0 0 auto;
  min-width: 120px;
}

.r-minerva__platform-picker {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
}

.r-minerva__label {
  font-size: 0.85rem;
  opacity: 0.8;
}

.r-minerva__torrents {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}

.r-minerva__torrent-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.4rem 0.65rem;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.04);
  cursor: pointer;
  font-size: 0.82rem;
}

.r-minerva__torrent-pill.is-selected {
  border-color: var(--romm-accent, #7c5cff);
  background: rgba(124, 92, 255, 0.18);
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
  gap: 0.5rem;
}

.r-minerva__results-meta {
  font-size: 0.8rem;
  opacity: 0.7;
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
