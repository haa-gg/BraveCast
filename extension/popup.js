// BraveCast Extension Popup Controller

const DEFAULT_HOST = "http://localhost:8099";
const PORT_FALLBACKS = [8099, 8100, 8101, 8102, 8103, 8104, 8105];
let targetHost = DEFAULT_HOST;
let receiverPin = "";

const deviceDot = document.getElementById('device-dot');
const deviceNameLabel = document.getElementById('device-name-label');
const deviceStatusText = document.getElementById('device-status-text');
const refreshDeviceBtn = document.getElementById('refresh-device-btn');
const settingsSection = document.getElementById('settings-section');
const toggleSettingsBtn = document.getElementById('toggle-settings-btn');
const targetHostInput = document.getElementById('target-host-input');
const saveHostBtn = document.getElementById('save-host-btn');
const streamsContainer = document.getElementById('streams-container');
const castTabBtn = document.getElementById('cast-tab-btn');
const cleanPageBtn = document.getElementById('clean-page-btn');
const clearStreamsBtn = document.getElementById('clear-streams-btn');

// Mini Remote elements
const miniRemote = document.getElementById('mini-remote');
const remoteStatePill = document.getElementById('remote-state-pill');
const remoteTitleLabel = document.getElementById('remote-title-label');
const mBtnPlayPause = document.getElementById('m-btn-playpause');
const mBtnBack = document.getElementById('m-btn-back');
const mBtnFwd = document.getElementById('m-btn-fwd');
const mBtnStop = document.getElementById('m-btn-stop');

// Load stored target host & optional PIN
chrome.storage.local.get({ targetHost: DEFAULT_HOST, receiverPin: "" }, (res) => {
  targetHost = res.targetHost || DEFAULT_HOST;
  receiverPin = res.receiverPin || "";
  targetHostInput.value = targetHost;
  checkDeviceStatus();
});

// Settings toggle
toggleSettingsBtn.addEventListener('click', () => {
  settingsSection.classList.toggle('open');
});

saveHostBtn.addEventListener('click', () => {
  let val = targetHostInput.value.trim();
  if (val && !val.startsWith('http://') && !val.startsWith('https://')) {
    val = 'http://' + val;
  }
  targetHost = val || DEFAULT_HOST;
  targetHostInput.value = targetHost;
  chrome.storage.local.set({ targetHost: targetHost });
  settingsSection.classList.remove('open');
  checkDeviceStatus();
});

refreshDeviceBtn.addEventListener('click', checkDeviceStatus);

async function pingCandidate(host, timeoutMs = 1800) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const r = await fetch(`${host}/api/ping`, { signal: controller.signal });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const data = await r.json();
    return { host, data };
  } finally {
    clearTimeout(timeoutId);
  }
}

function expandHostCandidates(rawHost) {
  const clean = (rawHost || DEFAULT_HOST).replace(/\/+$/, '');
  const list = [clean];
  try {
    const u = new URL(clean);
    const basePort = parseInt(u.port || '8099', 10);
    for (const p of PORT_FALLBACKS) {
      if (p !== basePort) {
        list.push(`${u.protocol}//${u.hostname}:${p}`);
      }
    }
    if (u.hostname !== 'localhost' && u.hostname !== '127.0.0.1') {
      for (const p of PORT_FALLBACKS) {
        list.push(`http://localhost:${p}`);
      }
    }
  } catch (_) {}
  return Array.from(new Set(list));
}

// Check device status (probes configured host and dynamic fallback ports)
async function checkDeviceStatus() {
  deviceDot.className = "dot";
  deviceStatusText.textContent = "Checking connection...";

  try {
    const candidates = expandHostCandidates(targetHost);
    let found = null;
    try {
      found = await pingCandidate(candidates[0], 1400);
    } catch (_) {
      found = await Promise.any(candidates.slice(1).map(h => pingCandidate(h, 1800)));
    }
    targetHost = found.host;
    targetHostInput.value = targetHost;
    chrome.storage.local.set({ targetHost: targetHost, deviceName: found.data.name || "BraveCast TV" });
    if (deviceNameLabel && found.data.name) {
      deviceNameLabel.textContent = found.data.name;
    }
    deviceDot.className = "dot online";
    deviceStatusText.textContent = `Online • ${found.host.replace(/^https?:\/\//, '')}`;
    pollPlaybackStatus();
  } catch (_) {
    deviceDot.className = "dot offline";
    deviceStatusText.textContent = "Unreachable / Asleep";
    miniRemote.style.display = "none";
  }
}

// Poll playback status to show mini remote
function pollPlaybackStatus() {
  fetch(`${targetHost}/api/status`)
    .then(r => r.json())
    .then(data => {
      if (data.state === 'playing' || data.state === 'paused') {
        miniRemote.style.display = "flex";
        remoteTitleLabel.textContent = (data.stream && data.stream.title) ? data.stream.title : "Live Video";
        if (data.state === 'playing') {
          remoteStatePill.textContent = "PLAYING";
          remoteStatePill.style.color = "#4ade80";
          mBtnPlayPause.textContent = "⏸️ Pause";
        } else {
          remoteStatePill.textContent = "PAUSED";
          remoteStatePill.style.color = "#eab308";
          mBtnPlayPause.textContent = "▶️ Play";
        }
      } else {
        miniRemote.style.display = "none";
      }
    })
    .catch(() => {
      miniRemote.style.display = "none";
    });
}

async function apiPost(path, payload) {
  const headers = { 'Content-Type': 'application/json' };
  if (receiverPin) headers['X-BraveCast-Pin'] = receiverPin;
  let res = await fetch(`${targetHost}${path}`, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload)
  });
  if (res.status === 401) {
    const entered = prompt("Enter BraveCast Receiver PIN:");
    if (entered !== null && entered.trim()) {
      receiverPin = entered.trim();
      chrome.storage.local.set({ receiverPin });
      headers['X-BraveCast-Pin'] = receiverPin;
      res = await fetch(`${targetHost}${path}`, {
        method: 'POST',
        headers,
        body: JSON.stringify(payload)
      });
    }
  }
  return res.json();
}

// Mini remote controls
function sendControl(action, value = null) {
  apiPost('/api/control', { action: action, value: value })
    .then(() => pollPlaybackStatus())
    .catch(err => console.error(err));
}

mBtnPlayPause.addEventListener('click', () => sendControl('toggle'));
mBtnBack.addEventListener('click', () => sendControl('seek', 'back'));
mBtnFwd.addEventListener('click', () => sendControl('seek', 'fwd'));
mBtnStop.addEventListener('click', () => sendControl('stop'));

// Cast action (always bumps TV immediately)
function castUrl(url, title, btnElement, mode = 'now', defaultLabel = "🚀 Cast to TV", extra = {}) {
  if (btnElement) {
    btnElement.textContent = "⏳ Sending...";
    btnElement.disabled = true;
  }

  const payload = Object.assign({
    url: url,
    title: title,
    mode: mode,
    addedBy: "Extension"
  }, extra);

  apiPost('/api/cast', payload)
  .then(res => {
    if (res && res.error) throw new Error(res.error);
    if (btnElement) {
      btnElement.textContent = "✅ Playing!";
      setTimeout(() => {
        btnElement.textContent = defaultLabel;
        btnElement.disabled = false;
      }, 2000);
    }
    setTimeout(pollPlaybackStatus, 800);
  })
  .catch(err => {
    alert("Cast failed. Make sure your BraveCast receiver is awake and running:\n" + err);
    if (btnElement) {
      btnElement.textContent = "❌ Failed";
      btnElement.disabled = false;
    }
  });
}

let activeTabIsDrm = false;

// Render streams
function renderStreams() {
  chrome.storage.local.get({ streams: [] }, (res) => {
    const streams = res.streams || [];

    if (streams.length === 0) {
      streamsContainer.innerHTML = activeTabIsDrm
        ? `
        <div class="empty-state">
          <div class="empty-icon">📦</div>
          <div class="empty-text">
            Prime Video uses Widevine DRM.<br>
            Click <strong>Cast Prime Video Page to TV</strong> below!
          </div>
        </div>
      `
        : `
        <div class="empty-state">
          <div class="empty-icon">🎬</div>
          <div class="empty-text">
            No video stream sniffed yet.<br>
            Start playback on any movie/video site!
          </div>
        </div>
      `;
      return;
    }

    streamsContainer.innerHTML = '';
    streams.forEach(stream => {
      const isHls = stream.url.includes('.m3u8');
      const ext = stream.streamType || (isHls ? "HLS" : "MP4");

      const card = document.createElement('div');
      card.className = "stream-card";

      card.innerHTML = `
        <div class="stream-card-header">
          <div class="stream-title" title="${stream.title}">${stream.title}</div>
          <span class="stream-type">${ext}</span>
        </div>
        <div class="btn-row">
          <button class="btn-beam" data-url="${encodeURIComponent(stream.url)}" data-title="${encodeURIComponent(stream.title)}">
            🚀 Cast to TV
          </button>
          <button class="btn-local" data-url="${encodeURIComponent(stream.url)}">
            Local
          </button>
        </div>
      `;

      // Wire 1-tap Cast (bumps TV immediately)
      const beamBtn = card.querySelector('.btn-beam');
      beamBtn.addEventListener('click', () => {
        castUrl(stream.url, stream.title, beamBtn, 'now', '🚀 Cast to TV', {
          referer: stream.referer || '',
          pageUrl: stream.pageUrl || '',
          streamType: stream.streamType || ''
        });
      });

      // Wire local player button
      const localBtns = card.querySelectorAll('.btn-local');
      localBtns.forEach(localBtn => {
        localBtn.addEventListener('click', () => {
          chrome.tabs.create({ url: chrome.runtime.getURL(`player.html?url=${encodeURIComponent(stream.url)}`) });
        });
      });

      streamsContainer.appendChild(card);
    });
  });
}

let castTabLabel = '📺 Cast Current Video Tab to TV';

chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
  const tab = tabs && tabs[0];
  const u = (tab && tab.url) ? tab.url.toLowerCase() : '';
  if (/(?:^|\/\/|[^a-z0-9])(amazon\.[a-z.]+|primevideo\.com)\//i.test(u)) {
    activeTabIsDrm = true;
    castTabLabel = '📦 Cast Prime Video Page to TV';
    castTabBtn.querySelector('span').textContent = castTabLabel;
  }
  renderStreams();
});

// Cast current web page tab directly (opens in Brave Kiosk with Cinema Auto-Maximize)
castTabBtn.addEventListener('click', async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab && tab.url) {
    castUrl(tab.url, tab.title || "Web Page", castTabBtn, 'now', castTabLabel, {
      source: 'webpage',
      pageUrl: tab.url
    });
  }
});

// Nuke ads and expand iframe (original feature preserved)
cleanPageBtn.addEventListener('click', async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (tab && tab.id) {
    chrome.scripting.executeScript({
      target: { tabId: tab.id },
      function: () => {
        const iframes = Array.from(document.querySelectorAll('iframe'));
        const mainIframe = iframes.find(f => f.src.includes('vid') || f.src.includes('embed') || f.src.includes('stream')) || iframes[0];

        if (mainIframe) {
          mainIframe.style.setProperty('position', 'fixed', 'important');
          mainIframe.style.setProperty('top', '0', 'important');
          mainIframe.style.setProperty('left', '0', 'important');
          mainIframe.style.setProperty('width', '100vw', 'important');
          mainIframe.style.setProperty('height', '100vh', 'important');
          mainIframe.style.setProperty('z-index', '2147483647', 'important');
          mainIframe.style.setProperty('background', '#000', 'important');
          document.body.style.setProperty('overflow', 'hidden', 'important');

          document.querySelectorAll('div').forEach(div => {
            if (parseInt(window.getComputedStyle(div).zIndex, 10) > 1000 && div !== mainIframe) {
              div.remove();
            }
          });
          alert("Iframe expanded fullscreen and ads nuked!");
        } else {
          alert("Couldn't find the video player on this page.");
        }
      }
    });
  }
});

// Clear streams
clearStreamsBtn.addEventListener('click', () => {
  chrome.storage.local.set({ streams: [] }, () => {
    chrome.action.setBadgeText({ text: "" });
    renderStreams();
  });
});
