import { get, put, post, api, fmtDateTime } from "../utils.js";
import { fmtNextAlert } from "../ui.js";

const INDICATORS = [
  { key: "rsi",        label: "RSI",                hint: "≤ low = LOW position size · &lt; mid = MED · ≥ mid = HIGH" },
  { key: "stochastic", label: "Stochastic",          hint: "≤ low = LOW · &lt; mid = MED · ≥ mid = HIGH" },
  { key: "s5fi",       label: "S&P 500 % Above 50DMA (S5FI)", hint: "≤ low = LOW · &lt; mid = MED · ≥ mid = HIGH" },
  { key: "fear_greed", label: "Fear & Greed",      hint: "≤ low = LOW · &lt; mid = MED · ≥ mid = HIGH" },
];

export const Settings = {
  data() {
    return {
      thresholds: null,
      secIdentity: "",
      saving: false,
      savingSec: false,
      message: null,
      messageClass: "",
      secMessage: null,
      secMessageClass: "",
      backupMessage: null,
      backupMessageClass: "",
      importing: false,
      smBackupMessage: null,
      smBackupMessageClass: "",
      smImporting: false,
      sysInfo: null,
      access: null,
      copyMessage: null,
      checkingUpdate: false,
      updating: false,
      sysMessage: null,
      sysMessageClass: "",
      maxPositionPct: 5,
      lotCurrency: "USD",
      commission: { per_share: 0.0035, minimum: 0.35, max_pct: 1.0, fees_per_share: 0.0002 },
      savingCommission: false,
      commissionMessage: null,
      commissionMessageClass: "",
      savingMax: false,
      maxMessage: null,
      maxMessageClass: "",
      fxRates: {},
      fxDraft: { from: "USD", to: "AUD", rate: null },
      savingFx: false,
      refreshingFx: false,
      fxMessage: null,
      fxMessageClass: "",
      ntfyNext: null,
      ntfy: { ntfy_server: "https://ntfy.sh", ntfy_topic: "", ntfy_click_url: "", alert_enabled: false,
              alert_all_quiet: false, alert_when: "after", alert_offset_min: 15, alert_up_by: "07:00",
              alert_catchup_days: 2 },
      alertModes: [
        { value: "before", label: "Before close" },
        { value: "after", label: "After close" },
        { value: "auto", label: "Auto" },
      ],
      savingNtfy: false,
      testingNtfy: false,
      ntfyMessage: null,
      ntfyMessageClass: "",
      smSchedule: { enabled: false, day: 5, time: "07:00", day_name: "Saturday", timezone: "", next_run: null, last_auto_run: null },
      savingSmSchedule: false,
      smScheduleMessage: null,
      pfSchedule: { enabled: true, day: 5, time: "09:00", next_run: null, last_run: null, running: false },
      pfMessage: null,
      pfMessageClass: "",
      savingPf: false,
      smScheduleMessageClass: "",
      weekdays: ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
      mcAuto: { enabled: false, time: "05:30", timezone: "", next_run: null, last_run: null },
      savingMcAuto: false,
      mcAutoMessage: null,
      mcAutoMessageClass: "",
      autoUpdate: { enabled: true, time: "02:00", timezone: "", next_run: null, last_check: null, last_result: null },
      savingAutoUpdate: false,
      autoUpdateMessage: null,
      autoUpdateMessageClass: "",
    };
  },
  async mounted() {
    await this.load();
    await this.loadSystem();
    await this.loadAccess();
    await this.loadMaxAndFx();
    await this.loadNtfy();
    await this.loadSchedules();
  },
  methods: {
    async loadAccess() {
      try {
        this.access = await get("/api/system/access");
      } catch (e) {
        this.access = null;
      }
    },
    async copyShareUrl() {
      try {
        await navigator.clipboard.writeText(this.shareUrl);
        this.copyMessage = "Copied";
      } catch (e) {
        this.copyMessage = "Copy failed";
      }
      setTimeout(() => { this.copyMessage = null; }, 2000);
    },
    async load() {
      try {
        this.thresholds = await get("/api/settings/pullback-thresholds");
        this.secIdentity = await get("/api/settings/sec-identity");
      } catch (e) {
        this.message = `Error loading: ${e.message}`;
        this.messageClass = "text-red";
        this.thresholds = null;
      }
    },
    async save() {
      this.saving = true;
      this.message = null;
      try {
        const payload = {};
        for (const { key } of INDICATORS) {
          const t = this.thresholds[key];
          payload[key] = { low: Number(t.low), mid: Number(t.mid) };
        }
        this.thresholds = await put("/api/settings/pullback-thresholds", payload);
        this.message = "Saved";
        this.messageClass = "text-green";
      } catch (e) {
        this.message = `Error: ${e.message}`;
        this.messageClass = "text-red";
      } finally {
        this.saving = false;
        setTimeout(() => { this.message = null; }, 3000);
      }
    },
    async saveSec() {
      this.savingSec = true;
      this.secMessage = null;
      try {
        await put("/api/settings/sec-identity", { email: this.secIdentity });
        this.secMessage = "Saved";
        this.secMessageClass = "text-green";
      } catch (e) {
        this.secMessage = `Error: ${e.message}`;
        this.secMessageClass = "text-red";
      } finally {
        this.savingSec = false;
        setTimeout(() => { this.secMessage = null; }, 3000);
      }
    },
    async exportBackup() {
      this.backupMessage = null;
      try {
        const r = await fetch("/api/backup/export");
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        const cd = r.headers.get("Content-Disposition") || "";
        const m = cd.match(/filename=([^;]+)/);
        a.href = url;
        a.download = m ? m[1].trim() : `horizon_backup.json`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        this.backupMessage = "Backup downloaded";
        this.backupMessageClass = "text-green";
      } catch (e) {
        this.backupMessage = `Error: ${e.message}`;
        this.backupMessageClass = "text-red";
      } finally {
        setTimeout(() => { this.backupMessage = null; }, 4000);
      }
    },
    triggerImport() {
      this.$refs.importFile.click();
    },
    async importBackup(event) {
      const file = event.target.files && event.target.files[0];
      event.target.value = "";
      if (!file) return;
      if (!confirm("This will OVERWRITE all current Horizon data with the contents of the backup. Continue?")) return;
      this.importing = true;
      this.backupMessage = null;
      try {
        const text = await file.text();
        const data = JSON.parse(text);
        const result = await api("POST", "/api/backup/import", data);
        const counts = result.imported || {};
        const total = Object.values(counts).reduce((a, b) => a + b, 0);
        this.backupMessage = `Imported ${total} rows. Reloading...`;
        this.backupMessageClass = "text-green";
        setTimeout(() => { window.location.reload(); }, 1200);
      } catch (e) {
        this.backupMessage = `Import failed: ${e.message}`;
        this.backupMessageClass = "text-red";
      } finally {
        this.importing = false;
      }
    },
    async exportSmartMoney() {
      this.smBackupMessage = null;
      try {
        const r = await fetch("/api/backup/smart-money/export");
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        const cd = r.headers.get("Content-Disposition") || "";
        const m = cd.match(/filename=([^;]+)/);
        a.href = url;
        a.download = m ? m[1].trim() : `smart_money_backup.db`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        this.smBackupMessage = "Smart money backup downloaded";
        this.smBackupMessageClass = "text-green";
      } catch (e) {
        this.smBackupMessage = `Error: ${e.message}`;
        this.smBackupMessageClass = "text-red";
      } finally {
        setTimeout(() => { this.smBackupMessage = null; }, 4000);
      }
    },
    triggerSmartMoneyImport() {
      this.$refs.smImportFile.click();
    },
    async importSmartMoney(event) {
      const file = event.target.files && event.target.files[0];
      event.target.value = "";
      if (!file) return;
      if (!confirm("This will OVERWRITE the current smart money database with the uploaded file. Continue?")) return;
      this.smImporting = true;
      this.smBackupMessage = null;
      try {
        const form = new FormData();
        form.append("file", file);
        const r = await fetch("/api/backup/smart-money/import", { method: "POST", body: form });
        const body = await r.json();
        if (!r.ok || !body.success) throw new Error(body.error || `HTTP ${r.status}`);
        this.smBackupMessage = "Smart money restored. Reloading...";
        this.smBackupMessageClass = "text-green";
        setTimeout(() => { window.location.reload(); }, 1200);
      } catch (e) {
        this.smBackupMessage = `Import failed: ${e.message}`;
        this.smBackupMessageClass = "text-red";
      } finally {
        this.smImporting = false;
      }
    },
    async loadSystem() {
      try {
        this.sysInfo = await get("/api/system/info");
      } catch (e) {
        this.sysInfo = { git_available: false, message: `Error: ${e.message}` };
      }
      try { this.autoUpdate = await get("/api/system/auto-update"); } catch (e) { console.error(e); }
    },
    async saveAutoUpdate() {
      this.savingAutoUpdate = true;
      this.autoUpdateMessage = null;
      try {
        this.autoUpdate = await put("/api/system/auto-update", {
          enabled: this.autoUpdate.enabled,
          time: this.autoUpdate.time,
        });
        this.autoUpdateMessage = "Saved";
        this.autoUpdateMessageClass = "text-green";
      } catch (e) {
        this.autoUpdateMessage = `Error: ${e.message}`;
        this.autoUpdateMessageClass = "text-red";
      } finally {
        this.savingAutoUpdate = false;
        setTimeout(() => { this.autoUpdateMessage = null; }, 3000);
      }
    },
    async checkForUpdate() {
      this.checkingUpdate = true;
      this.sysMessage = null;
      try {
        this.sysInfo = await post("/api/system/check");
        this.sysMessage = this.sysInfo.behind
          ? `${this.sysInfo.behind} update${this.sysInfo.behind === 1 ? "" : "s"} available`
          : "Already up to date";
        this.sysMessageClass = "text-green";
      } catch (e) {
        this.sysMessage = `Error: ${e.message}`;
        this.sysMessageClass = "text-red";
      } finally {
        this.checkingUpdate = false;
        setTimeout(() => { this.sysMessage = null; }, 4000);
      }
    },
    async runUpdate() {
      if (!confirm("Pull latest changes and restart Horizon? The app will be unreachable for a few seconds.")) return;
      this.updating = true;
      this.sysMessage = "Pulling latest…";
      this.sysMessageClass = "";
      try {
        const result = await post("/api/system/update");
        if (!result.restarting) {
          this.sysMessage = result.message || "Already up to date";
          this.sysMessageClass = "text-green";
          this.updating = false;
          return;
        }
        const note = result.deps_error
          ? " (new dependencies failed to install — run update.sh from host to rebuild)"
          : result.image_changed
            ? " (Dockerfile/compose changed — run update.sh from host to rebuild)"
            : "";
        this.sysMessage = `Updated ${result.before}→${result.after}. Restarting…${note}`;
        this.sysMessageClass = "text-green";
        await this.waitForRestart(result.after);
      } catch (e) {
        this.sysMessage = `Update failed: ${e.message}`;
        this.sysMessageClass = "text-red";
        this.updating = false;
      }
    },
    async waitForRestart(targetSha) {
      const start = Date.now();
      const timeoutMs = 90_000;
      while (Date.now() - start < timeoutMs) {
        await new Promise(r => setTimeout(r, 2000));
        try {
          const info = await get("/api/system/info");
          if (info && info.full_sha && info.full_sha.startsWith(targetSha)) {
            this.sysMessage = "Restart complete. Reloading…";
            setTimeout(() => window.location.reload(), 700);
            return;
          }
        } catch (e) { /* still down */ }
      }
      this.sysMessage = "Restart taking longer than expected — reload manually if needed.";
      this.sysMessageClass = "text-red";
      this.updating = false;
    },
    async loadMaxAndFx() {
      try {
        this.maxPositionPct = Number(await get("/api/settings/max-position-pct")) || 5;
        const port = await get("/api/settings/portfolio");
        this.lotCurrency = (port && port.lot_currency) || "USD";
        this.fxRates = await get("/api/settings/fx-rates") || {};
        const c = await get("/api/settings/commission");
        if (c) this.commission = c;
      } catch (e) { console.error(e); }
    },
    async saveCommission() {
      this.savingCommission = true;
      this.commissionMessage = null;
      try {
        const r = await put("/api/settings/commission", this.commission);
        const { recomputed, ...sched } = r;
        this.commission = sched;
        this.commissionMessage = `Saved · recalculated ${r.recomputed || 0} closed trades`;
        this.commissionMessageClass = "text-green";
      } catch (e) {
        this.commissionMessage = `Error: ${e.message}`;
        this.commissionMessageClass = "text-red";
      } finally {
        this.savingCommission = false;
        setTimeout(() => { this.commissionMessage = null; }, 4000);
      }
    },
    async saveMax() {
      this.savingMax = true;
      this.maxMessage = null;
      try {
        const v = await put("/api/settings/max-position-pct", { value: Number(this.maxPositionPct) });
        this.maxPositionPct = Number(v);
        const lc = await put("/api/settings/lot-currency", { lot_currency: this.lotCurrency });
        this.lotCurrency = lc.lot_currency;
        this.maxMessage = "Saved";
        this.maxMessageClass = "text-green";
      } catch (e) {
        this.maxMessage = `Error: ${e.message}`;
        this.maxMessageClass = "text-red";
      } finally {
        this.savingMax = false;
        setTimeout(() => { this.maxMessage = null; }, 3000);
      }
    },
    fxEntries() {
      return Object.entries(this.fxRates).map(([k, v]) => ({ pair: k, ...v }));
    },
    async refreshFx() {
      this.refreshingFx = true;
      this.fxMessage = null;
      try {
        await post("/api/settings/fx-rates/refresh", {
          from: (this.fxDraft.from || "USD").toUpperCase(),
          to: (this.fxDraft.to || "AUD").toUpperCase(),
        });
        this.fxRates = await get("/api/settings/fx-rates") || {};
        this.fxMessage = "Refreshed from open.er-api.com";
        this.fxMessageClass = "text-green";
      } catch (e) {
        this.fxMessage = `Error: ${e.message}`;
        this.fxMessageClass = "text-red";
      } finally {
        this.refreshingFx = false;
        setTimeout(() => { this.fxMessage = null; }, 4000);
      }
    },
    async saveFxOverride() {
      if (!this.fxDraft.rate || this.fxDraft.rate <= 0) {
        this.fxMessage = "Enter a positive rate";
        this.fxMessageClass = "text-red";
        return;
      }
      this.savingFx = true;
      this.fxMessage = null;
      try {
        await put("/api/settings/fx-rates", {
          from: (this.fxDraft.from || "USD").toUpperCase(),
          to: (this.fxDraft.to || "AUD").toUpperCase(),
          rate: Number(this.fxDraft.rate),
        });
        this.fxRates = await get("/api/settings/fx-rates") || {};
        this.fxDraft.rate = null;
        this.fxMessage = "Manual override saved";
        this.fxMessageClass = "text-green";
      } catch (e) {
        this.fxMessage = `Error: ${e.message}`;
        this.fxMessageClass = "text-red";
      } finally {
        this.savingFx = false;
        setTimeout(() => { this.fxMessage = null; }, 3000);
      }
    },
    async loadSchedules() {
      try {
        const [sm, mc, pf] = await Promise.all([
          get("/api/smart-money/schedule"),
          get("/api/market-data/auto"),
          get("/api/research-import/schedule").catch(() => null),
        ]);
        this.smSchedule = sm;
        this.mcAuto = mc;
        if (pf) this.pfSchedule = pf;
      } catch (e) { console.error(e); }
    },
    async savePfSchedule(runNow) {
      this.savingPf = true;
      this.pfMessage = null;
      try {
        this.pfSchedule = await put("/api/research-import/schedule", {
          enabled: this.pfSchedule.enabled,
          day: Number(this.pfSchedule.day),
          time: this.pfSchedule.time,
        });
        if (runNow) {
          await post("/api/research-import/run", {});
          this.pfMessage = "Running — results land on Research → Import";
        } else {
          this.pfMessage = "Saved";
        }
        this.pfMessageClass = "text-green";
      } catch (e) {
        this.pfMessage = `Error: ${e.message}`;
        this.pfMessageClass = "text-red";
      } finally {
        this.savingPf = false;
        setTimeout(() => { this.pfMessage = null; }, 4000);
      }
    },
    async saveSmSchedule() {
      this.savingSmSchedule = true;
      this.smScheduleMessage = null;
      try {
        this.smSchedule = await put("/api/smart-money/schedule", {
          enabled: this.smSchedule.enabled,
          day: Number(this.smSchedule.day),
          time: this.smSchedule.time,
        });
        this.smScheduleMessage = "Saved";
        this.smScheduleMessageClass = "text-green";
      } catch (e) {
        this.smScheduleMessage = `Error: ${e.message}`;
        this.smScheduleMessageClass = "text-red";
      } finally {
        this.savingSmSchedule = false;
        setTimeout(() => { this.smScheduleMessage = null; }, 3000);
      }
    },
    async saveMcAuto() {
      this.savingMcAuto = true;
      this.mcAutoMessage = null;
      try {
        this.mcAuto = await put("/api/market-data/auto", {
          enabled: this.mcAuto.enabled,
          time: this.mcAuto.time,
        });
        this.mcAutoMessage = "Saved";
        this.mcAutoMessageClass = "text-green";
      } catch (e) {
        this.mcAutoMessage = `Error: ${e.message}`;
        this.mcAutoMessageClass = "text-red";
      } finally {
        this.savingMcAuto = false;
        setTimeout(() => { this.mcAutoMessage = null; }, 3000);
      }
    },
    async loadNtfy() {
      try {
        const s = await get("/api/alerts/settings");
        this.ntfy = {
          ntfy_server: s.ntfy_server, ntfy_topic: s.ntfy_topic, ntfy_click_url: s.ntfy_click_url || "",
          alert_enabled: s.alert_enabled, alert_all_quiet: !!s.alert_all_quiet,
          alert_when: s.alert_when, alert_offset_min: s.alert_offset_min, alert_up_by: s.alert_up_by,
          alert_catchup_days: s.alert_catchup_days,
        };
        this.ntfyNext = s;
      } catch (e) { console.error(e); }
    },
    // Preview the next alert for the unsaved timing values (spec §5).
    async previewTiming() {
      const q = new URLSearchParams({
        alert_when: this.ntfy.alert_when, alert_offset_min: this.ntfy.alert_offset_min ?? "",
        alert_up_by: this.ntfy.alert_up_by || "",
      });
      try { this.ntfyNext = await get(`/api/alerts/timing-preview?${q}`); } catch (e) { /* keep the last one */ }
    },
    setAlertWhen(v) { this.ntfy.alert_when = v; this.previewTiming(); },
    async saveNtfy() {
      this.savingNtfy = true;
      this.ntfyMessage = null;
      try {
        await put("/api/alerts/settings", this.ntfy);
        this.ntfyMessage = "Saved";
        this.loadNtfy();
        this.ntfyMessageClass = "text-green";
      } catch (e) {
        this.ntfyMessage = `Error: ${e.message}`;
        this.ntfyMessageClass = "text-red";
      } finally {
        this.savingNtfy = false;
        setTimeout(() => { this.ntfyMessage = null; }, 3000);
      }
    },
    async testNtfy() {
      this.testingNtfy = true;
      this.ntfyMessage = null;
      try {
        await post("/api/alerts/test", {});
        this.ntfyMessage = "Test push sent — check your phone";
        this.ntfyMessageClass = "text-green";
      } catch (e) {
        this.ntfyMessage = `Test failed: ${e.message}`;
        this.ntfyMessageClass = "text-red";
      } finally {
        this.testingNtfy = false;
        setTimeout(() => { this.ntfyMessage = null; }, 4000);
      }
    },
    async resetDefaults() {
      if (!confirm("Reset all pullback thresholds to defaults?")) return;
      try {
        this.thresholds = await post("/api/settings/pullback-thresholds/reset");
        this.message = "Reset to defaults";
        this.messageClass = "text-green";
        setTimeout(() => { this.message = null; }, 3000);
      } catch (e) {
        this.message = `Error: ${e.message}`;
        this.messageClass = "text-red";
      }
    },
  },
  computed: {
    indicators() { return INDICATORS; },
    lastUpdated() {
      const d = this.sysInfo && this.sysInfo.date;
      if (!d) return null;
      const dt = new Date(d);
      if (isNaN(dt)) return null;
      return dt.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
    },
    // Address other devices on the same network can use to reach this server.
    // If you already reached the app via a real network address, that same URL
    // works for other devices — so just use the current origin. Only when you're
    // on localhost do we fall back to the server-detected LAN IP.
    shareUrl() {
      const loc = window.location;
      const isLocal = /^(localhost|127\.|0\.0\.0\.0|\[?::1\]?)$/.test(loc.hostname);
      if (!isLocal) return loc.origin;
      const ip = this.access && this.access.lan_ip;
      if (!ip) return null;
      const port = loc.port ? `:${loc.port}` : "";
      return `${loc.protocol}//${ip}${port}`;
    },
    qrSvg() {
      if (!this.shareUrl || typeof window.qrcode !== "function") return null;
      try {
        const qr = window.qrcode(0, "M");   // 0 = auto-size, M = medium error correction
        qr.addData(this.shareUrl);
        qr.make();
        return qr.createSvgTag({ cellSize: 6, margin: 12, scalable: true });
      } catch (e) {
        return null;
      }
    },
  },
  template: `
    <div>
      <h1>Settings</h1>

      <div class="grid-2">
      <div class="card">
        <h3>Connect from your phone</h3>
        <template v-if="shareUrl">
          <p class="text-muted">
            On the same Wi-Fi network, scan this QR code (or open the link) to load Horizon on another device.
          </p>
          <div style="display: flex; align-items: center; gap: 1.25rem; flex-wrap: wrap;">
            <div v-if="qrSvg" v-html="qrSvg"
                 style="width: 180px; height: 180px; background: #fff; padding: 8px; border-radius: 8px; flex-shrink: 0;"></div>
            <div>
              <div style="font-family: monospace; font-size: 1.05rem; margin-bottom: 0.6rem;">{{ shareUrl }}</div>
              <div class="toolbar">
                <button class="btn-ghost" @click="copyShareUrl">Copy Link</button>
                <span class="text-green">{{ copyMessage }}</span>
              </div>
              <p class="text-muted" style="font-size: 0.8rem; margin: 0.5rem 0 0;">
                Not connecting? Both devices must be on the same network. Over Tailscale, use your Tailscale IP instead.
              </p>
            </div>
          </div>
        </template>
        <div class="text-muted" v-else>
          <p style="margin-top: 0;">Couldn't determine a shareable network address.</p>
          <p style="font-size: 0.85rem; margin-bottom: 0;" v-if="access && access.in_docker">
            You're viewing this via <code>localhost</code> inside Docker, so the app can't see your computer's
            network IP. Either open Horizon using your computer's IP (then this QR fills in automatically), or set
            <code>HORIZON_HOST_IP</code> to your computer's address when starting the container.
          </p>
          <p style="font-size: 0.85rem; margin-bottom: 0;" v-else>
            Open Horizon using your computer's network IP and this QR code will fill in automatically.
          </p>
        </div>
      </div>

      <div class="card" v-if="sysInfo">
        <h3>App Updates</h3>
        <p class="text-muted" v-if="!sysInfo.git_available">Automatic updates aren't available for this install.</p>
        <div v-else>
          <div style="margin-bottom: 1rem;">
            <div v-if="sysInfo.behind > 0" class="text-green" style="font-weight: 600; font-size: 1.05rem;">
              {{ sysInfo.behind }} update{{ sysInfo.behind === 1 ? '' : 's' }} available
            </div>
            <div v-else style="font-weight: 600; font-size: 1.05rem;">✓ Horizon is up to date</div>
            <div class="text-muted" style="font-size: 0.85rem; margin-top: 0.3rem;" v-if="lastUpdated">
              Last updated {{ lastUpdated }}
            </div>
            <div class="text-muted" style="font-size: 0.85rem; margin-top: 0.3rem;" v-if="sysInfo.dirty">
              Some local files have changed — automatic update is paused to avoid overwriting them.
            </div>
          </div>
          <div class="toolbar">
            <button class="btn-ghost" :disabled="checkingUpdate || updating" @click="checkForUpdate">
              {{ checkingUpdate ? "Checking…" : "Check for Updates" }}
            </button>
            <button class="btn-primary"
                    :disabled="updating || sysInfo.dirty || !sysInfo.behind"
                    @click="runUpdate">
              {{ updating ? "Updating…" : (sysInfo.behind ? "Update & Restart" : "Up to date") }}
            </button>
            <span :class="sysMessageClass">{{ sysMessage }}</span>
          </div>

          <h4 style="margin-top: 1.25rem;">Nightly auto-update</h4>
          <p class="text-muted" style="font-size: 0.85rem;">
            Checks once a day and, if there's a new version, updates and restarts on its own —
            the same as pressing Update &amp; Restart. It waits if an alert check or data fetch is
            running, and catches up at startup if the machine was off.
          </p>
          <div class="settings-fields">
            <div class="field">
              <label>Time ({{ autoUpdate.timezone || "this device" }})</label>
              <input type="text" v-model="autoUpdate.time" placeholder="02:00" style="max-width: 8rem;">
            </div>
          </div>
          <label class="check-inline">
            <input type="checkbox" v-model="autoUpdate.enabled"> Nightly auto-update enabled
          </label>
          <p class="text-muted" style="font-size: 0.85rem;">
            <template v-if="autoUpdate.enabled">Next check {{ fmtDateTime(autoUpdate.next_run) }}</template>
            <template v-if="autoUpdate.last_check"><template v-if="autoUpdate.enabled"> · </template>last checked {{ fmtDateTime(autoUpdate.last_check) }} — {{ autoUpdate.last_result }}</template>
          </p>
          <div class="toolbar">
            <button class="btn-primary" :disabled="savingAutoUpdate" @click="saveAutoUpdate">
              {{ savingAutoUpdate ? "Saving…" : "Save" }}
            </button>
            <span :class="autoUpdateMessageClass">{{ autoUpdateMessage }}</span>
          </div>
        </div>
      </div>
      </div>

      <div class="card" v-if="thresholds">
        <h3>Pullback / Correction Thresholds</h3>
        <p class="text-muted">
          Each indicator scores 1 (LOW), 2 (MED), or 3 (HIGH). The worst score
          across the four sets the position size — LOW = 2%, MED = 1.5%, HIGH = 1%.
        </p>
        <div class="table-wrap"><table class="table">
          <thead>
            <tr>
              <th>Indicator</th>
              <th>Low (≤)</th>
              <th>Mid (&lt;)</th>
              <th class="hide-phone">Hint</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="ind in indicators" :key="ind.key">
              <td>{{ ind.label }}</td>
              <td>
                <input type="number" step="0.1" v-model.number="thresholds[ind.key].low" style="width: 80px;">
              </td>
              <td>
                <input type="number" step="0.1" v-model.number="thresholds[ind.key].mid" style="width: 80px;">
              </td>
              <td class="text-muted hide-phone" v-html="ind.hint"></td>
            </tr>
          </tbody>
        </table></div>
        <div class="toolbar">
          <button class="btn-primary" :disabled="saving" @click="save">
            {{ saving ? "Saving..." : "Save Thresholds" }}
          </button>
          <button class="btn-ghost" @click="resetDefaults">Reset to Defaults</button>
          <span :class="messageClass">{{ message }}</span>
        </div>
      </div>

      <div class="card">
        <h3>Smart Money Auto-Update</h3>
        <p class="text-muted">
          Runs the same SEC 13F update as the button on the Smart Money tab, once a week.
          Gurus file in bursts around the 45-day deadline after each quarter ends, so weekly
          is as often as there is anything new to find. If the machine is off at the scheduled
          time, the run happens when Horizon next starts.
        </p>
        <div class="settings-fields">
          <div class="field">
            <label>Day</label>
            <select v-model.number="smSchedule.day">
              <option v-for="(d, i) in weekdays" :key="i" :value="i">{{ d }}</option>
            </select>
          </div>
          <div class="field">
            <label>Time ({{ smSchedule.timezone || "this device" }})</label>
            <input type="text" v-model="smSchedule.time" placeholder="07:00" style="max-width: 8rem;">
          </div>
        </div>
        <label class="check-inline">
          <input type="checkbox" v-model="smSchedule.enabled"> Weekly auto-update enabled
        </label>
        <p class="text-muted" v-if="smSchedule.enabled">
          Next run {{ fmtDateTime(smSchedule.next_run) }}<template v-if="smSchedule.last_auto_run"> · last ran {{ fmtDateTime(smSchedule.last_auto_run) }}</template>
        </p>
        <div class="toolbar">
          <button class="btn-primary" :disabled="savingSmSchedule" @click="saveSmSchedule">
            {{ savingSmSchedule ? "Saving…" : "Save" }}
          </button>
          <span :class="smScheduleMessageClass">{{ smScheduleMessage }}</span>
        </div>
      </div>

      <div class="card">
        <h3>Weekly Research Prefill</h3>
        <p class="text-muted">
          Re-runs Prefill on every holding and every confirmed Candidate, so the label, the
          valuation and the research date stay current (a live Candidate never ages off the Buy
          list). Written-off stocks wait for an import or a hand Prefill. A label that changes
          waits for Confirm on Research → Import. If the machine is off at the slot, it runs
          when Horizon next starts.
        </p>
        <div class="settings-fields">
          <div class="field">
            <label>Day</label>
            <select v-model.number="pfSchedule.day">
              <option v-for="(d, i) in weekdays" :key="i" :value="i">{{ d }}</option>
            </select>
          </div>
          <div class="field">
            <label>Time ({{ pfSchedule.timezone || "this device" }})</label>
            <input type="text" v-model="pfSchedule.time" placeholder="09:00" style="max-width: 8rem;">
          </div>
        </div>
        <label class="check-inline">
          <input type="checkbox" v-model="pfSchedule.enabled"> Weekly Prefill enabled
        </label>
        <p class="text-muted" v-if="pfSchedule.enabled">
          Next run {{ fmtDateTime(pfSchedule.next_run) }}<template v-if="pfSchedule.last_run"> · last ran {{ fmtDateTime(pfSchedule.last_run.at) }} ({{ pfSchedule.last_run.ok }} updated<template v-if="pfSchedule.last_run.failed">, {{ pfSchedule.last_run.failed }} failed</template>)</template>
        </p>
        <div class="toolbar">
          <button class="btn-primary" :disabled="savingPf" @click="savePfSchedule(false)">
            {{ savingPf ? "Saving…" : "Save" }}
          </button>
          <button class="btn-ghost" :disabled="savingPf || pfSchedule.running" @click="savePfSchedule(true)">Run now</button>
          <span :class="pfMessageClass">{{ pfMessage }}</span>
        </div>
      </div>

      <div class="card">
        <h3>Market Check Auto-Fill</h3>
        <p class="text-muted">
          Fetches all six indicators at this time each morning and saves the day's market check
          (under today's local date), so the gate is already computed when you open the app. Sources: FRED (St. Louis Fed), Yahoo (VIX),
          CNN (Fear &amp; Greed), and RSI / Stochastic / S5FI computed from S&amp;P 500 price data —
          nothing is read off TradingView. You can still fetch on demand from the Market Check tab.
        </p>
        <div class="settings-fields">
          <div class="field">
            <label>Time ({{ mcAuto.timezone || "this device" }})</label>
            <input type="text" v-model="mcAuto.time" placeholder="05:30" style="max-width: 8rem;">
          </div>
        </div>
        <label class="check-inline">
          <input type="checkbox" v-model="mcAuto.enabled"> Daily auto-fill enabled
        </label>
        <p class="text-muted" v-if="mcAuto.enabled || mcAuto.last_run">
          <template v-if="mcAuto.enabled && mcAuto.next_run">Next run {{ fmtDateTime(mcAuto.next_run) }}</template><template v-if="mcAuto.enabled && mcAuto.next_run && mcAuto.last_run"> · </template><template v-if="mcAuto.last_run">last ran {{ fmtDateTime(mcAuto.last_run) }}</template>
        </p>
        <div class="toolbar">
          <button class="btn-primary" :disabled="savingMcAuto" @click="saveMcAuto">
            {{ savingMcAuto ? "Saving…" : "Save" }}
          </button>
          <span :class="mcAutoMessageClass">{{ mcAutoMessage }}</span>
        </div>
      </div>

      <div class="card">
        <h3>SEC Identity (Smart Money Updates)</h3>
        <p class="text-muted">
          Provide your email address for SEC Edgar access. This is required to update the smart money guru holdings database.
        </p>
        <div style="margin-bottom: 1rem;">
          <label>Email Address</label>
          <input type="email" v-model="secIdentity" placeholder="your.email@example.com" style="width: 100%; max-width: 300px;">
        </div>
        <div class="toolbar">
          <button class="btn-primary" :disabled="savingSec" @click="saveSec">
            {{ savingSec ? "Saving..." : "Save SEC Email" }}
          </button>
          <span :class="secMessageClass">{{ secMessage }}</span>
        </div>
      </div>

      <div class="card">
        <h3>Alert Notifications (ntfy)</h3>
        <p class="text-muted">
          Push buy/sell alerts to your phone. Install the <strong>ntfy</strong> app, subscribe to your topic,
          and Horizon posts signals to it. Public ntfy.sh topics are readable by anyone who knows the name —
          use a long random topic, or self-host ntfy.
        </p>
        <div class="settings-fields">
          <div class="field">
            <label>ntfy server</label>
            <input type="text" v-model="ntfy.ntfy_server" placeholder="https://ntfy.sh">
          </div>
          <div class="field">
            <label>Topic</label>
            <input type="text" v-model="ntfy.ntfy_topic" placeholder="horizon-<long-random>">
          </div>
          <div class="field">
            <label>Open Horizon on tap (Tailscale address)</label>
            <input type="text" v-model="ntfy.ntfy_click_url" placeholder="http://100.x.x.x:5001">
            <span class="text-muted live-source">Tapping a push opens the Alerts tab here. Blank = tap does nothing.</span>
          </div>
          <div class="field">
            <label>When</label>
            <div class="seg" role="radiogroup" aria-label="Alert timing">
              <button v-for="m in alertModes" :key="m.value" type="button" role="radio"
                      :aria-checked="ntfy.alert_when === m.value ? 'true' : 'false'"
                      :class="{ on: ntfy.alert_when === m.value }" @click="setAlertWhen(m.value)">{{ m.label }}</button>
            </div>
            <span class="text-muted live-source">
              Measured from the NYSE close (13:00 on early-close days; no alert on market holidays).
              <strong>Before close</strong> checks the bar still trading at its live price and marks pushes
              <em>provisional</em>; a short message follows after the close only if one did not hold.
              <strong>After close</strong> sends confirmed signals only. <strong>Auto</strong> goes before the
              close when that lands at or after "usually up by", otherwise after.
            </span>
          </div>
          <div class="field">
            <label>Offset (minutes from the close)</label>
            <input type="number" min="1" max="120" v-model.number="ntfy.alert_offset_min" @change="previewTiming" style="max-width: 8rem;">
          </div>
          <div class="field" v-if="ntfy.alert_when === 'auto'">
            <label>Usually up by (your time)</label>
            <input type="time" v-model="ntfy.alert_up_by" @change="previewTiming" style="max-width: 8rem;">
          </div>
          <div class="field" v-if="ntfyNext && ntfyNext.next_check_at">
            <span class="live-source" style="color: var(--text)">Next alert:
              <strong>{{ fmtNextAlert(ntfyNext.next_check_at, ntfyNext.next_check_mode, ntfyNext.local_tz) }}</strong></span>
          </div>
          <div class="field">
            <label>Catch-up window (business days)</label>
            <input type="number" min="0" max="10" v-model.number="ntfy.alert_catchup_days" style="max-width: 8rem;">
            <span class="text-muted live-source">
              When the server was off, push signals up to this many business days old once it's back.
              Weekends don't count, so Friday's signal still arrives Monday. 0 = only the latest close.
            </span>
          </div>
        </div>
        <label class="check-inline">
          <input type="checkbox" v-model="ntfy.alert_enabled"> Alerts enabled
        </label>
        <label class="check-inline">
          <input type="checkbox" v-model="ntfy.alert_all_quiet"> Send "all quiet" when there's nothing to do
        </label>
        <div class="toolbar">
          <button class="btn-primary" :disabled="savingNtfy" @click="saveNtfy">
            {{ savingNtfy ? "Saving…" : "Save" }}
          </button>
          <button class="btn-ghost" :disabled="testingNtfy" @click="testNtfy">
            {{ testingNtfy ? "Sending…" : "Send test push" }}
          </button>
          <span :class="ntfyMessageClass">{{ ntfyMessage }}</span>
        </div>
      </div>

      <div class="card">
        <h3>Position Sizing</h3>
        <p class="text-muted">
          Maximum allowed position size as a percent of your portfolio. Trades above this threshold are flagged in amber on the Trades tab.
          The suggested lot (per-trade amount) is shown in the currency you pick: on Home, Market Check,
          the gate pill and the alert push.
        </p>
        <div class="toolbar" style="flex-wrap: wrap;">
          <label style="margin: 0;">Max Position %</label>
          <input type="number" step="0.1" min="0.1" max="100" v-model.number="maxPositionPct" style="width: 100px;">
          <label style="margin: 0;">Show lot in</label>
          <select v-model="lotCurrency" style="width: auto;">
            <option value="USD">USD (US stocks)</option>
            <option value="BASE">Portfolio currency</option>
          </select>
          <button class="btn-primary" :disabled="savingMax" @click="saveMax">
            {{ savingMax ? "Saving..." : "Save" }}
          </button>
          <span :class="maxMessageClass">{{ maxMessage }}</span>
        </div>
      </div>

      <div class="card">
        <h3>Brokerage Commission (IBKR Tiered)</h3>
        <p class="text-muted">
          Estimates the fee for any trade that doesn't state one: a per-share commission with a
          minimum per order, capped at a % of trade value, plus exchange and regulatory fees per
          share. Imported fills carry IBKR's actual charge and ignore this. It is deducted from
          both the buy and the sell when P/L and ROI are worked out. Any trade can override it with
          actual dollars in its Entry/Exit Fee fields. Saving recalculates every closed trade that
          hasn't been overridden.
        </p>
        <div class="toolbar" style="flex-wrap: wrap;">
          <label style="margin: 0;">US$/share</label>
          <input type="number" step="0.0001" min="0" v-model.number="commission.per_share" style="width: 90px;">
          <label style="margin: 0;">Min US$</label>
          <input type="number" step="0.01" min="0" v-model.number="commission.minimum" style="width: 80px;">
          <label style="margin: 0;">Max % of value</label>
          <input type="number" step="0.05" min="0" max="10" v-model.number="commission.max_pct" style="width: 80px;">
          <label style="margin: 0;">Fees US$/share</label>
          <input type="number" step="0.0001" min="0" v-model.number="commission.fees_per_share" style="width: 90px;">
          <button class="btn-primary" :disabled="savingCommission" @click="saveCommission">
            {{ savingCommission ? "Saving..." : "Save" }}
          </button>
          <span :class="commissionMessageClass">{{ commissionMessage }}</span>
        </div>
      </div>

      <div class="card">
        <h3>Currency Conversion</h3>
        <p class="text-muted">
          FX rates are fetched automatically from open.er-api.com (free, no key) and cached per day.
          You can also override any rate manually below — manual rates take priority over fetched ones.
        </p>
        <div class="toolbar" style="flex-wrap: wrap; gap: .5rem;">
          <label style="margin: 0;">From</label>
          <input type="text" v-model="fxDraft.from" style="width: 70px; text-transform: uppercase;">
          <label style="margin: 0;">To</label>
          <input type="text" v-model="fxDraft.to" style="width: 70px; text-transform: uppercase;">
          <label style="margin: 0;">Rate</label>
          <input type="number" step="0.0001" v-model.number="fxDraft.rate" style="width: 110px;" placeholder="manual rate">
          <button class="btn-ghost" :disabled="refreshingFx" @click="refreshFx">
            {{ refreshingFx ? "Fetching…" : "Fetch Live" }}
          </button>
          <button class="btn-primary" :disabled="savingFx" @click="saveFxOverride">
            {{ savingFx ? "Saving…" : "Save Manual Rate" }}
          </button>
          <span :class="fxMessageClass">{{ fxMessage }}</span>
        </div>
        <div v-if="fxEntries().length" class="table-wrap" style="margin-top: 1rem;">
          <table class="table">
            <thead>
              <tr><th>Pair</th><th class="num">Rate</th><th>Source</th><th>Updated</th></tr>
            </thead>
            <tbody>
              <tr v-for="e in fxEntries()" :key="e.pair">
                <td><strong>{{ e.pair.replace('_', ' → ') }}</strong></td>
                <td class="num">{{ Number(e.rate).toFixed(4) }}</td>
                <td>{{ e.source }}</td>
                <td class="text-muted">{{ e.updated_at }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <h3>Data Backup</h3>
        <p class="text-muted">
          Export a full JSON backup of all Horizon data (market checks, valuations, research, trades, settings).
          Run before updates so you can restore if anything goes wrong.
        </p>
        <div class="toolbar">
          <button class="btn-primary" @click="exportBackup">Export Backup</button>
          <button class="btn-ghost" :disabled="importing" @click="triggerImport">
            {{ importing ? "Importing..." : "Import Backup" }}
          </button>
          <input type="file" accept="application/json,.json" ref="importFile" @change="importBackup" style="display:none;">
          <span :class="backupMessageClass">{{ backupMessage }}</span>
        </div>
      </div>

      <div class="card">
        <h3>Smart Money Backup</h3>
        <p class="text-muted">
          Export or restore the smart money database (SEC 13F guru holdings). Useful when moving to a new machine
          so you don't have to re-run the full SEC refresh.
        </p>
        <div class="toolbar">
          <button class="btn-primary" @click="exportSmartMoney">Export Smart Money</button>
          <button class="btn-ghost" :disabled="smImporting" @click="triggerSmartMoneyImport">
            {{ smImporting ? "Importing..." : "Import Smart Money" }}
          </button>
          <input type="file" accept=".db,application/octet-stream" ref="smImportFile" @change="importSmartMoney" style="display:none;">
          <span :class="smBackupMessageClass">{{ smBackupMessage }}</span>
        </div>
      </div>
    </div>
  `,
  setup() { return { fmtNextAlert, fmtDateTime }; },
};
