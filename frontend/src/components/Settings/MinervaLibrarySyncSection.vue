<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useSnackbar } from "@/composables/useSnackbar";
import { RButton, RIcon } from "@/lib";
import api from "@/services/api";
import platformApi from "@/services/api/platform";
import storePlatforms, { type Platform } from "@/stores/platforms";

interface MinervaCatalogItem {
  path: string;
  group_name: string;
  name: string;
  size_text: string;
}

const REGIONS = [
  { key: "USA", label: "美版 (USA) — 推薦，不重複" },
  { key: "Japan", label: "日版 (Japan)" },
  { key: "Asia", label: "台/港/中 (Taiwan / China / HK)" },
  { key: "Europe", label: "歐版 (Europe)" },
  { key: "", label: "全部地區（檔案數量較多）" },
] as const;

const PLATFORM_MAP: Array<[string[], string]> = [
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
const platformsStore = storePlatforms();

const rommPlatforms = ref<Platform[]>([]);
const selectedPlatformId = ref<number | null>(null);
const catalog = ref<MinervaCatalogItem[]>([]);
const catalogFilter = ref("");
const selectedCatalogPath = ref("");
const selectedRegion = ref("USA");

const loading = ref(false);
const syncing = ref(false);
const clearing = ref(false);
const initializingPlatforms = ref(false);

async function handleInitEmptyPlatforms() {
  initializingPlatforms.value = true;
  try {
    const { data } = await api.post<{ created: string[]; total_folders: number }>(
      "/minerva/platforms/init-empty",
    );
    platformsStore.setShowEmptyPlatforms(true);
    const platforms = await platformsStore.fetchPlatforms({ force: true });
    rommPlatforms.value = platforms;
    snackbar.success(
      data.created.length > 0
        ? `已建立 ${data.created.length} 個新平台（${data.created.join(", ")}）並顯示於側邊欄`
        : `所有資料夾（共 ${data.total_folders} 個）都已在平台清單中，已開啟側邊欄顯示`,
    );
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "初始化平台資料夾失敗");
  } finally {
    initializingPlatforms.value = false;
  }
}
const lastResult = ref<{
  platform_name: string;
  added: number;
  skipped: number;
  total_catalog: number;
} | null>(null);

const filteredCatalog = computed(() => {
  const q = catalogFilter.value.trim().toLowerCase();
  if (!q) return catalog.value;
  return catalog.value.filter(
    (c) =>
      c.name.toLowerCase().includes(q) ||
      c.group_name.toLowerCase().includes(q),
  );
});

function autoMatchCatalogForPlatform(platform: Platform | undefined) {
  if (!platform || catalog.value.length === 0) return;
  const hints = [platform.fs_slug, platform.slug, platform.name]
    .filter(Boolean)
    .map((s) => s.toLowerCase());
  for (const [keys, targetName] of PLATFORM_MAP) {
    if (hints.some((h) => keys.some((k) => h === k || h.includes(k)))) {
      const found = catalog.value.find(
        (c) => c.name.toLowerCase() === targetName.toLowerCase(),
      );
      if (found) {
        selectedCatalogPath.value = found.path;
        return;
      }
    }
  }
}

watch(selectedPlatformId, (pid) => {
  const p = rommPlatforms.value.find((item) => item.id === pid);
  autoMatchCatalogForPlatform(p);
});

async function bootstrap() {
  loading.value = true;
  try {
    const [platResp, catResp] = await Promise.all([
      platformApi.getPlatforms(),
      api.get<{ platforms: MinervaCatalogItem[] }>("/minerva/catalog"),
    ]);
    rommPlatforms.value = platResp.data
      .slice()
      .sort((a, b) => (a.display_name || a.name).localeCompare(b.display_name || b.name));
    catalog.value = catResp.data.platforms;

    if (rommPlatforms.value.length > 0) {
      selectedPlatformId.value = rommPlatforms.value[0]?.id ?? null;
      autoMatchCatalogForPlatform(rommPlatforms.value[0]);
    }
  } catch {
    snackbar.error("載入平台或 Minerva 目錄失敗");
  } finally {
    loading.value = false;
  }
}

async function handleSyncToLibrary() {
  if (!selectedPlatformId.value || !selectedCatalogPath.value) return;
  const catItem = catalog.value.find((c) => c.path === selectedCatalogPath.value);
  syncing.value = true;
  lastResult.value = null;
  try {
    const { data } = await api.post<{
      platform_id: number;
      platform_name: string;
      added: number;
      skipped: number;
      total_catalog: number;
    }>("/minerva/library/sync", {
      platform_id: selectedPlatformId.value,
      path: selectedCatalogPath.value,
      name: catItem?.name ?? "",
      region: selectedRegion.value,
    });
    lastResult.value = data;
    snackbar.success(
      `已將 ${data.added} 款雲端遊戲匯入「${data.platform_name}」遊戲庫（略過 ${data.skipped} 款已有遊戲）`,
    );
  } catch (err: unknown) {
    const e = err as { response?: { data?: { detail?: string } } };
    snackbar.error(e?.response?.data?.detail || "匯入遊戲清單失敗");
  } finally {
    syncing.value = false;
  }
}

async function handleClearMissing() {
  if (!selectedPlatformId.value) return;
  clearing.value = true;
  try {
    const { data } = await api.delete<{ deleted: number }>(
      `/minerva/library/${selectedPlatformId.value}/missing`,
    );
    snackbar.success(`已清除 ${data.deleted} 筆尚未下載的雲端清單（本地 ROM 均保留）`);
  } catch {
    snackbar.error("清除雲端清單失敗");
  } finally {
    clearing.value = false;
  }
}

onMounted(() => {
  void bootstrap();
});
</script>

<template>
  <section class="r-minerva-sync">
    <header class="r-minerva-sync__head">
      <h2>Minerva 雲端遊戲清單匯入</h2>
      <p>
        將 Minerva Archive 的遊戲清單直接匯入指定平台的遊戲庫（標記為「尚未下載」並附上封面）。
        不會建立任何假檔案；在平台遊戲庫中會與本地 ROM 混合顯示，點進遊戲詳情頁即可一鍵 BT 下載。
      </p>
    </header>

    <div class="r-minerva-sync__toggle-bar">
      <label class="r-minerva-sync__switch">
        <input
          type="checkbox"
          :checked="platformsStore.showEmptyPlatforms"
          @change="
            platformsStore.setShowEmptyPlatforms(
              ($event.target as HTMLInputElement).checked,
            )
          "
        />
        <span>在側邊欄顯示空白平台（含尚未匯入遊戲的新建資料夾，方便點選雲端清單）</span>
      </label>
      <RButton
        variant="tonal"
        size="sm"
        :disabled="initializingPlatforms"
        @click="handleInitEmptyPlatforms"
      >
        <RIcon name="mdi-folder-plus-outline" />
        {{ initializingPlatforms ? "建立中..." : "一鍵建立所有空白資料夾平台" }}
      </RButton>
    </div>

    <div class="r-minerva-sync__form">
      <div class="r-minerva-sync__field">
        <label>1. 選擇要更新的 RomM 平台</label>
        <select v-model="selectedPlatformId" class="r-minerva-sync__select" :disabled="loading">
          <option v-for="p in rommPlatforms" :key="p.id" :value="p.id">
            {{ p.display_name || p.name }} ({{ p.fs_slug }})
          </option>
        </select>
      </div>

      <div class="r-minerva-sync__field">
        <label>2. 對應 Minerva 線上遊戲庫</label>
        <div class="r-minerva-sync__row">
          <input
            v-model="catalogFilter"
            type="text"
            class="r-minerva-sync__input r-minerva-sync__input--sm"
            placeholder="篩選名稱..."
          />
          <select v-model="selectedCatalogPath" class="r-minerva-sync__select" :disabled="loading">
            <option v-for="c in filteredCatalog" :key="c.path" :value="c.path">
              [{{ c.group_name }}] {{ c.name }} ({{ c.size_text }})
            </option>
          </select>
        </div>
      </div>

      <div class="r-minerva-sync__field">
        <label>3. 匯入地區篩選</label>
        <select v-model="selectedRegion" class="r-minerva-sync__select">
          <option v-for="r in REGIONS" :key="r.key" :value="r.key">
            {{ r.label }}
          </option>
        </select>
      </div>

      <div class="r-minerva-sync__actions">
        <RButton
          variant="primary"
          :disabled="syncing || loading || !selectedPlatformId || !selectedCatalogPath"
          @click="handleSyncToLibrary"
        >
          <RIcon name="mdi-cloud-sync-outline" />
          {{ syncing ? "正在匯入清單與封面..." : "匯入 / 更新遊戲清單到遊戲庫" }}
        </RButton>
        <RButton
          variant="text"
          :disabled="clearing || syncing || !selectedPlatformId"
          @click="handleClearMissing"
        >
          <RIcon name="mdi-delete-sweep-outline" />
          {{ clearing ? "清除中..." : "清除此平台未下載的雲端清單" }}
        </RButton>
      </div>

      <div v-if="lastResult" class="r-minerva-sync__result">
        <strong>{{ lastResult.platform_name }}</strong>：共新增
        <strong>{{ lastResult.added }}</strong> 款雲端遊戲、略過
        <strong>{{ lastResult.skipped }}</strong> 款已存在遊戲（原始清單共
        {{ lastResult.total_catalog.toLocaleString() }} 筆）。
      </div>
    </div>
  </section>
</template>

<style scoped>
.r-minerva-sync {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  max-width: 780px;
}

.r-minerva-sync__head h2 {
  margin: 0;
  font-size: 1.15rem;
}

.r-minerva-sync__head p {
  margin: 0.35rem 0 0;
  opacity: 0.78;
  font-size: 0.88rem;
  line-height: 1.5;
}

.r-minerva-sync__toggle-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: color-mix(in srgb, var(--r-color-surface-variant) 45%, transparent);
  border: 1px solid color-mix(in srgb, var(--r-color-on-surface) 10%, transparent);
}

.r-minerva-sync__switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  cursor: pointer;
}

.r-minerva-sync__form {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
  padding: 1rem 1.25rem;
  border-radius: 12px;
  border: 1px solid rgba(255, 255, 255, 0.1);
  background: rgba(255, 255, 255, 0.03);
}

.r-minerva-sync__field {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}

.r-minerva-sync__field label {
  font-size: 0.85rem;
  font-weight: 600;
  opacity: 0.85;
}

.r-minerva-sync__row {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
}

.r-minerva-sync__select,
.r-minerva-sync__input {
  flex: 1;
  min-width: 220px;
  padding: 0.55rem 0.75rem;
  border-radius: 8px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(0, 0, 0, 0.25);
  color: inherit;
  font-size: 0.9rem;
}

.r-minerva-sync__input--sm {
  flex: 0 0 160px;
  min-width: 120px;
}

.r-minerva-sync__actions {
  display: flex;
  gap: 0.75rem;
  flex-wrap: wrap;
  margin-top: 0.25rem;
}

.r-minerva-sync__result {
  padding: 0.65rem 0.85rem;
  border-radius: 8px;
  background: rgba(56, 211, 153, 0.12);
  border: 1px solid rgba(56, 211, 153, 0.3);
  font-size: 0.88rem;
}
</style>
