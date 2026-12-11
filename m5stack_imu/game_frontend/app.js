const API_BASE = window.location.origin;
const MAX_HP = 3000;
const MAX_MP = 100;
const MAX_STAMINA = 100;
const ATTACK_LEVELS = {
  light: { multiplier: 1, label: "輕擊" },
  medium: { multiplier: 2, label: "中擊" },
  strong: { multiplier: 5, label: "重擊" },
};
const SIMULATED_ATTACKS = {
  light: { power: 4.2, staminaMultiplier: 1 },
  medium: { power: 6, staminaMultiplier: 2 },
  strong: { power: 7.5, staminaMultiplier: 5 },
};

const skills = {
  FIREBALL: { name: "爆裂火球", icon: "🔥", damage: 250, mpCost: 30, hitClass: "hit-fire" },
  THUNDER: { name: "雷霆萬鈞", icon: "⚡", damage: 550, mpCost: 60, hitClass: "hit-thunder" },
  WIND_CUT: { name: "疾風斬", icon: "🌀", damage: 200, mpCost: 20, hitClass: "hit-wind" },
};
const poseSkills = {
  hands_up: "FIREBALL",
  arms_crossed: "THUNDER",
  arm_extended: "WIND_CUT",
};
const poseNames = {
  hands_up: "雙手舉高",
  arms_crossed: "雙手交叉放胸前",
  arm_extended: "單手平舉",
  unknown: "未辨識",
};

let hp = MAX_HP;
let mp = 0;
let stamina = MAX_STAMINA;
let serialPort = null;
let bleDevice = null;
let posePollingTimer = null;
let poseRequestPending = false;
let lastPose = "unknown";
let originalMonsterUrl = "";
let transparentMonsterUrl = "";
let showingTransparent = false;

const element = (id) => document.getElementById(id);
const monster = element("monster");

function setStatus(message, connected = false) {
  const status = element("connectionStatus");
  status.textContent = message;
  status.classList.toggle("connected", connected);
}

function updateUI() {
  element("hpText").textContent = `${hp} / ${MAX_HP}`;
  element("staminaText").textContent = `${Math.floor(stamina)} / ${MAX_STAMINA}`;
  element("mpText").textContent = `${mp} / ${MAX_MP}`;
  element("hpBar").style.width = `${(hp / MAX_HP) * 100}%`;
  element("staminaBar").style.width = `${(stamina / MAX_STAMINA) * 100}%`;
  element("mpBar").style.width = `${(mp / MAX_MP) * 100}%`;
  document.querySelectorAll("[data-skill]").forEach((button) => {
    const skill = skills[button.dataset.skill];
    const ready = mp >= skill.mpCost;
    const state = document.querySelector(`[data-skill-state="${button.dataset.skill}"]`);
    button.disabled = !ready;
    state.textContent = ready ? "能量足夠・可施放" : `還差 ${skill.mpCost - mp} MP`;
    state.classList.toggle("ready", ready);
  });
}

function showHit(hitClass) {
  monster.classList.remove("hit-normal", "hit-fire", "hit-thunder", "hit-wind");
  void monster.offsetWidth;
  monster.classList.add(hitClass);
  window.setTimeout(() => monster.classList.remove(hitClass), 170);
}

function applyDamage(damage, hitClass) {
  hp = Math.max(0, hp - damage);
  showHit(hitClass);
  updateUI();
  if (hp === 0) {
    element("battleMessage").textContent = "👾 怪物倒下了！新敵人即將出現！";
    window.setTimeout(() => {
      hp = MAX_HP;
      updateUI();
      element("battleMessage").textContent = "新一輪開始！";
    }, 1200);
  }
}

function normalAttack(data) {
  const power = Number(data.power);
  if (!Number.isFinite(power) || power <= 0) {
    element("signalMonitor").textContent = `忽略無效揮擊資料：${JSON.stringify(data)}`;
    return;
  }
  const fallbackLevel = power >= 7 ? "strong" : power >= 5 ? "medium" : "light";
  const level = ATTACK_LEVELS[data.level] ? data.level : fallbackLevel;
  const multiplier = Number(data.staminaMultiplier) === ATTACK_LEVELS[level].multiplier
    ? Number(data.staminaMultiplier)
    : ATTACK_LEVELS[level].multiplier;
  const staminaCost = multiplier;
  if (stamina < staminaCost) {
    element("battleMessage").textContent =
      `體力不足，無法發動${ATTACK_LEVELS[level].label}（需要 ${staminaCost} STA）`;
    return;
  }

  stamina -= staminaCost;
  const damage = Math.round(power * 15);
  const mpGain = Math.min(30, Math.round(power * 3));
  mp = Math.min(MAX_MP, mp + mpGain);
  applyDamage(damage, "hit-normal");
  element("battleMessage").textContent =
    `⚔️ ${ATTACK_LEVELS[level].label}造成 ${damage} 傷害，消耗 ${staminaCost} STA，MP +${mpGain}`;
  updateUI();
}

function castSkill(skillKey, source = "手動") {
  const skill = skills[skillKey];
  if (!skill) return;
  if (mp < skill.mpCost) {
    element("battleMessage").textContent =
      `MP 不足，${source}無法施放【${skill.name}】（需要 ${skill.mpCost}）`;
    return;
  }
  mp -= skill.mpCost;
  applyDamage(skill.damage, skill.hitClass);
  element("battleMessage").textContent =
    `${skill.icon} ${source}施放【${skill.name}】，造成 ${skill.damage} 傷害！`;
  updateUI();
}

function processDeviceMessage(text, source) {
  element("signalMonitor").textContent = `${source} 收到：${text}`;
  try {
    const data = JSON.parse(text);
    if (data.event === "ATTACK") normalAttack(data);
  } catch {
    element("signalMonitor").textContent = `${source} 資料格式錯誤：${text}`;
  }
}

function simulateM5Attack() {
  const level = element("simulationLevel").value;
  const attack = SIMULATED_ATTACKS[level];
  if (!attack) return;
  processDeviceMessage(JSON.stringify({
    event: "ATTACK",
    power: attack.power,
    level,
    staminaMultiplier: attack.staminaMultiplier,
  }), "空白鍵模擬");
}

async function connectBluetooth() {
  if (!navigator.bluetooth) {
    setStatus("此瀏覽器不支援 Web Bluetooth");
    return;
  }
  try {
    setStatus("正在搜尋 PoseStrike-M5...");
    bleDevice = await navigator.bluetooth.requestDevice({
      filters: [{ name: "PoseStrike-M5" }],
      optionalServices: ["4fafc201-1fb5-459e-8fcc-c5c9c331914b"],
    });
    bleDevice.addEventListener("gattserverdisconnected", () => {
      setStatus("M5Stack 藍牙已斷線");
      element("bleConnectButton").disabled = false;
    });
    const server = await bleDevice.gatt.connect();
    const service = await server.getPrimaryService("4fafc201-1fb5-459e-8fcc-c5c9c331914b");
    const characteristic = await service.getCharacteristic("beb5483e-36e1-4688-b7f5-ea07361b26a8");
    await characteristic.startNotifications();
    characteristic.addEventListener("characteristicvaluechanged", (event) => {
      const text = new TextDecoder().decode(event.target.value).trim();
      processDeviceMessage(text, "藍牙");
    });
    element("bleConnectButton").disabled = true;
    element("serialConnectButton").disabled = true;
    setStatus("藍牙已連接", true);
  } catch (error) {
    setStatus(`藍牙連線失敗：${error.message}`);
  }
}

async function connectSerial() {
  if (!navigator.serial) {
    setStatus("此瀏覽器不支援 Web Serial");
    return;
  }
  try {
    serialPort = await navigator.serial.requestPort();
    await serialPort.open({ baudRate: 115200 });
    element("bleConnectButton").disabled = true;
    element("serialConnectButton").disabled = true;
    setStatus("USB 序列埠已連接", true);

    const decoder = new TextDecoderStream();
    const pipeClosed = serialPort.readable.pipeTo(decoder.writable);
    const reader = decoder.readable.getReader();
    let buffer = "";
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() || "";
        for (const line of lines) {
          const trimmed = line.trim();
          if (trimmed) processDeviceMessage(trimmed, "USB");
        }
      }
    } finally {
      reader.releaseLock();
      await pipeClosed.catch(() => {});
    }
  } catch (error) {
    setStatus(`USB 連線失敗：${error.message}`);
    element("bleConnectButton").disabled = false;
    element("serialConnectButton").disabled = false;
  }
}

async function poseApiRequest(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: { "Content-Type": "application/json", ...options.headers },
  });
  let payload;
  try {
    payload = await response.json();
  } catch {
    payload = {};
  }
  if (!response.ok) {
    const error = new Error(payload.detail || payload.error || `HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

function showPoseResult(result, pose) {
  const skill = skills[poseSkills[pose]];
  const confidence = Number.isFinite(result.confidence)
    ? `・信心度 ${Math.round(result.confidence * 100)}%`
    : "";
  if (!skill) {
    element("poseMessage").textContent = `辨識結果：${poseNames[pose]}${confidence}`;
    return;
  }

  const energyState = mp >= skill.mpCost
    ? "能量足夠"
    : `MP 不足（${mp}/${skill.mpCost}）`;
  element("poseMessage").textContent =
    `辨識結果：${poseNames[pose]} → ${skill.name}・${energyState}${confidence}`;
}

async function pollPose() {
  if (poseRequestPending) return;
  poseRequestPending = true;
  try {
    const result = await poseApiRequest("/api/pose/latest");
    const pose = poseNames[result.pose] ? result.pose : "unknown";
    showPoseResult(result, pose);
    if (pose !== lastPose) {
      lastPose = pose;
      const skill = poseSkills[pose];
      if (skill) castSkill(skill, `姿勢「${poseNames[pose]}」`);
    }
  } catch (error) {
    if (error.status !== 409) {
      element("cameraStatus").textContent = `姿勢 API 錯誤：${error.message}`;
    }
  } finally {
    poseRequestPending = false;
  }
}

function setPoseServiceActive(status) {
  lastPose = status.latest && poseNames[status.latest.pose]
    ? status.latest.pose
    : "unknown";
  element("cameraStatus").textContent = "攝影機辨識執行中；網頁每 250ms 更新最新結果";
  element("cameraStartButton").disabled = true;
  element("cameraStopButton").disabled = false;
  if (status.latest) showPoseResult(status.latest, lastPose);
  if (posePollingTimer !== null) window.clearInterval(posePollingTimer);
  void pollPose();
  posePollingTimer = window.setInterval(pollPose, 250);
}

function cameraApiUnavailableMessage(error) {
  const apiOrigins = ["http://127.0.0.1:8000", "http://localhost:8000"];
  if (!apiOrigins.includes(window.location.origin)) {
    return "請透過 http://127.0.0.1:8000/game/ 開啟遊戲（不可直接用 file:// 或其他網頁伺服器開啟）。";
  }
  if (error instanceof TypeError || error.message.toLowerCase().includes("failed to fetch")) {
    return "連不到姿勢 API。請在 m5stack_imu 目錄執行「py -m uvicorn pose_api.app:app --host 127.0.0.1 --port 8000」，再開啟 http://127.0.0.1:8000/game/。";
  }
  return error.message;
}

async function restorePoseService() {
  try {
    const status = await poseApiRequest("/api/camera/status");
    if (status.running) setPoseServiceActive(status);
    else element("cameraStatus").textContent = "攝影機尚未啟動";
  } catch (error) {
    element("cameraStatus").textContent = cameraApiUnavailableMessage(error);
  }
}

async function startPoseDetection() {
  element("cameraStartButton").disabled = true;
  try {
    let status = await poseApiRequest("/api/camera/status");
    if (!status.running) {
      try {
        status = await poseApiRequest("/api/camera/start", { method: "POST" });
      } catch (error) {
        if (error.status !== 409) throw error;
        status = await poseApiRequest("/api/camera/status");
        if (!status.running) throw error;
      }
    }
    setPoseServiceActive(status);
  } catch (error) {
    element("cameraStatus").textContent =
      `無法啟動攝影機：${cameraApiUnavailableMessage(error)}`;
    element("cameraStartButton").disabled = false;
  }
}

async function stopPoseDetection() {
  if (posePollingTimer !== null) window.clearInterval(posePollingTimer);
  posePollingTimer = null;
  try {
    await poseApiRequest("/api/camera/stop", { method: "POST" });
    element("cameraStatus").textContent = "攝影機辨識已停止";
  } catch (error) {
    element("cameraStatus").textContent = `停止攝影機失敗：${error.message}`;
  } finally {
    element("cameraStartButton").disabled = false;
    element("cameraStopButton").disabled = true;
    element("poseMessage").textContent = "目前姿勢：等待辨識";
  }
}

function removeBackground(image) {
  const canvas = document.createElement("canvas");
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  context.drawImage(image, 0, 0);
  const imageData = context.getImageData(0, 0, canvas.width, canvas.height);
  const { data } = imageData;
  const width = canvas.width;
  const height = canvas.height;
  const [red, green, blue] = data;
  const visited = new Uint8Array(width * height);
  const queue = [];
  for (let x = 0; x < width; x++) queue.push(x, (height - 1) * width + x);
  for (let y = 0; y < height; y++) queue.push(y * width, y * width + width - 1);
  while (queue.length) {
    const index = queue.pop();
    if (visited[index]) continue;
    visited[index] = 1;
    const pixel = index * 4;
    const distance = Math.hypot(data[pixel] - red, data[pixel + 1] - green, data[pixel + 2] - blue);
    if (distance > 45) continue;
    data[pixel + 3] = 0;
    const x = index % width;
    const y = Math.floor(index / width);
    if (x > 0) queue.push(index - 1);
    if (x < width - 1) queue.push(index + 1);
    if (y > 0) queue.push(index - width);
    if (y < height - 1) queue.push(index + width);
  }
  context.putImageData(imageData, 0, 0);
  return canvas.toDataURL("image/png");
}

function loadMonsterImage(file) {
  if (!file) return;
  originalMonsterUrl = URL.createObjectURL(file);
  const image = new Image();
  image.onload = () => {
    transparentMonsterUrl = removeBackground(image);
    showingTransparent = true;
    element("monsterImage").src = transparentMonsterUrl;
    element("monsterImage").style.display = "block";
    element("monsterEmoji").hidden = true;
    monster.classList.add("transparent");
    element("toggleImageButton").hidden = false;
    element("toggleImageButton").textContent = "顯示原圖";
  };
  image.onerror = () => {
    element("battleMessage").textContent = "圖片載入失敗，請選擇其他圖片";
  };
  image.src = originalMonsterUrl;
}

function toggleMonsterImage() {
  if (!originalMonsterUrl || !transparentMonsterUrl) return;
  showingTransparent = !showingTransparent;
  element("monsterImage").src = showingTransparent ? transparentMonsterUrl : originalMonsterUrl;
  monster.classList.toggle("transparent", showingTransparent);
  element("toggleImageButton").textContent = showingTransparent ? "顯示原圖" : "顯示去背圖";
}

document.querySelectorAll("[data-skill]").forEach((button) => {
  button.addEventListener("click", () => castSkill(button.dataset.skill));
});
element("bleConnectButton").addEventListener("click", connectBluetooth);
element("serialConnectButton").addEventListener("click", connectSerial);
element("cameraStartButton").addEventListener("click", startPoseDetection);
element("cameraStopButton").addEventListener("click", stopPoseDetection);
element("simulateAttackButton").addEventListener("click", simulateM5Attack);
element("monsterFile").addEventListener("change", (event) => loadMonsterImage(event.target.files[0]));
element("toggleImageButton").addEventListener("click", toggleMonsterImage);
void restorePoseService();
window.addEventListener("keydown", (event) => {
  const target = event.target;
  if (
    event.repeat
    || target instanceof HTMLInputElement
    || target instanceof HTMLTextAreaElement
    || target instanceof HTMLSelectElement
    || target.isContentEditable
  ) return;
  if (event.code === "Space") {
    event.preventDefault();
    simulateM5Attack();
    return;
  }
  const skillByKey = { "1": "FIREBALL", "2": "THUNDER", "3": "WIND_CUT" };
  if (skillByKey[event.key]) castSkill(skillByKey[event.key]);
});

window.setInterval(() => {
  stamina = Math.min(MAX_STAMINA, stamina + 1);
  updateUI();
}, 1000);
updateUI();
