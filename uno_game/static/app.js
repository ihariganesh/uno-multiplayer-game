(() => {
  "use strict";

  const SESSION_KEY = "uno_session_v1";
  const HEARTBEAT_MS = 20000;
  const MAX_RECONNECT_DELAY_MS = 10000;
  const MAX_CHAT_TEXT_LENGTH = 240;
  const MAX_CHAT_HISTORY = 50;

  // === DOM References ===
  const els = {
    errorBanner: document.getElementById("error-banner"),
    errorBannerText: document.getElementById("error-banner-text"),
    errorBannerClose: document.getElementById("error-banner-close"),

    viewLanding: document.getElementById("view-landing"),
    viewLobby: document.getElementById("view-lobby"),
    viewGame: document.getElementById("view-game"),

    landingForm: document.getElementById("landing-form"),
    playerNameInput: document.getElementById("player-name-input"),
    roomCodeInput: document.getElementById("room-code-input"),
    btnCreateRoom: document.getElementById("btn-create-room"),
    btnJoinRoom: document.getElementById("btn-join-room"),
    reconnectNotice: document.getElementById("reconnect-notice"),
    landingWsStatus: document.getElementById("landing-ws-status"),

    lobbyWsStatus: document.getElementById("lobby-ws-status"),
    lobbyRoomCode: document.getElementById("lobby-room-code"),
    btnCopyCode: document.getElementById("btn-copy-code"),
    btnCopyInvite: document.getElementById("btn-copy-invite"),
    copyFeedback: document.getElementById("copy-feedback"),
    lobbyPlayerCount: document.getElementById("lobby-player-count"),
    lobbyPlayersList: document.getElementById("lobby-players-list"),
    lobbyWaitNote: document.getElementById("lobby-wait-note"),
    btnStartGame: document.getElementById("btn-start-game"),
    btnLobbyLeave: document.getElementById("btn-lobby-leave"),

    lobbyChatRoom: document.getElementById("lobby-chat-room"),
    lobbyChatCount: document.getElementById("lobby-chat-count"),
    lobbyChatLog: document.getElementById("lobby-chat-log"),
    lobbyChatNotice: document.getElementById("lobby-chat-notice"),
    lobbyChatForm: document.getElementById("lobby-chat-form"),
    lobbyChatInput: document.getElementById("lobby-chat-input"),

    gameRoomCode: document.getElementById("game-room-code"),
    gameWsStatus: document.getElementById("game-ws-status"),
    btnGameLeave: document.getElementById("btn-game-leave"),
    opponentsStrip: document.getElementById("opponents-strip"),
    tableCenter: document.getElementById("table-center"),
    tableCallout: document.getElementById("table-callout"),
    directionPill: document.getElementById("direction-pill"),
    directionIcon: document.getElementById("direction-icon"),
    directionText: document.getElementById("direction-text"),
    activeColorPill: document.getElementById("active-color-pill"),
    activeColorText: document.getElementById("active-color-text"),
    btnDrawPile: document.getElementById("btn-draw-pile"),
    drawPileCount: document.getElementById("draw-pile-count"),
    discardPileCard: document.getElementById("discard-pile-card"),
    discardPileCount: document.getElementById("discard-pile-count"),
    turnStatusBanner: document.getElementById("turn-status-banner"),
    turnHeadline: document.getElementById("turn-headline"),
    lastActionText: document.getElementById("last-action-text"),
    actionLogList: document.getElementById("action-log-list"),

    gameChatRoom: document.getElementById("game-chat-room"),
    gameChatCount: document.getElementById("game-chat-count"),
    gameChatLog: document.getElementById("game-chat-log"),
    gameChatNotice: document.getElementById("game-chat-notice"),
    gameChatForm: document.getElementById("game-chat-form"),
    gameChatInput: document.getElementById("game-chat-input"),

    youName: document.getElementById("you-name"),
    youCardCount: document.getElementById("you-card-count"),
    youUnoBadge: document.getElementById("you-uno-badge"),
    drawnDecisionControls: document.getElementById("drawn-decision-controls"),
    btnPlayDrawn: document.getElementById("btn-play-drawn"),
    btnPassTurn: document.getElementById("btn-pass-turn"),
    btnCallUno: document.getElementById("btn-call-uno"),
    handCards: document.getElementById("hand-cards"),

    modalWild: document.getElementById("modal-wild"),
    wildModalTitle: document.getElementById("wild-modal-title"),
    wildModalSubtitle: document.getElementById("wild-modal-subtitle"),
    btnWildCancel: document.getElementById("btn-wild-cancel"),

    modalGameover: document.getElementById("modal-gameover"),
    gameoverWinnerBanner: document.getElementById("gameover-winner-banner"),
    gameoverScores: document.getElementById("gameover-scores"),
    gameoverRematchNote: document.getElementById("gameover-rematch-note"),
    btnPlayAgain: document.getElementById("btn-play-again"),
    btnGameoverLeave: document.getElementById("btn-gameover-leave")
  };

  // === Client State ===
  let ws = null;
  let heartbeatTimer = null;
  let reconnectTimer = null;
  let bannerTimer = null;
  let copyTimer = null;
  let chatNoticeTimers = { lobby: null, game: null };
  let reconnectAttempt = 0;

  let currentState = null;
  let pendingAction = null;
  let pendingWildCardId = null;
  let wildPickerMode = null; // "play_card" | "choose_initial_color" | null
  let isAutoReconnecting = false;
  let isLeaving = false;

  // === Animation & Chat State ===
  let animTracker = createEmptyAnimTracker(null);
  let lastHandSignature = null;

  const chatState = {
    roomCode: null,
    messagesById: new Map(),
    orderedMessages: []
  };

  function createEmptyAnimTracker(roomCode = null) {
    return {
      roomCode,
      status: null,
      topCardId: null,
      discardCount: 0,
      drawCount: 0,
      handIds: [],
      oppCounts: {},
      lastAction: "",
      currentTurnPlayerId: null,
      direction: 1,
      activeColor: null,
      matchCount: 0,
      seqCounters: { deal: 0, draw: 0, play: 0 },
      animTimers: {}
    };
  }

  function clearAllAnimTimers(tracker) {
    if (!tracker || !tracker.animTimers) return;
    for (const key of Object.keys(tracker.animTimers)) {
      if (tracker.animTimers[key]) {
        clearTimeout(tracker.animTimers[key]);
        delete tracker.animTimers[key];
      }
    }
  }

  function scheduleChannelTimer(channel, fn, delayMs) {
    if (animTracker.animTimers[channel]) {
      clearTimeout(animTracker.animTimers[channel]);
      delete animTracker.animTimers[channel];
    }
    animTracker.animTimers[channel] = setTimeout(() => {
      delete animTracker.animTimers[channel];
      fn();
    }, delayMs);
  }

  function resetAnimState(nextRoomCode = null) {
    clearAllAnimTimers(animTracker);
    animTracker = createEmptyAnimTracker(nextRoomCode);
    lastHandSignature = null;

    els.viewGame.removeAttribute("data-last-anim");
    els.viewGame.setAttribute("data-anim-deal-count", "0");
    els.viewGame.setAttribute("data-anim-draw-count", "0");
    els.viewGame.setAttribute("data-anim-play-count", "0");
    els.viewGame.setAttribute("data-active-color", "none");
    if (els.tableCenter) {
      els.tableCenter.setAttribute("data-active-color", "none");
      els.tableCenter.classList.remove("anim-color-flash");
    }
    if (els.tableCallout) {
      els.tableCallout.classList.remove("is-visible");
      els.tableCallout.textContent = "";
    }
    els.handCards.classList.remove("anim-deal");
    els.btnDrawPile.classList.remove("anim-draw-pile");
    els.discardPileCard.classList.remove("anim-discard-land");
    if (els.directionPill) {
      els.directionPill.classList.remove("anim-dir-flip", "is-ccw");
    }
    els.discardPileCard.textContent = "";
    els.handCards.textContent = "";
    for (const node of document.querySelectorAll(".flying-card-overlay")) {
      node.remove();
    }
  }

  // === Session Storage Helpers ===
  function loadSession() {
    try {
      const raw = sessionStorage.getItem(SESSION_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (
        parsed &&
        typeof parsed.room_code === "string" &&
        typeof parsed.player_id === "string" &&
        typeof parsed.player_token === "string" &&
        parsed.room_code &&
        parsed.player_token
      ) {
        return parsed;
      }
      return null;
    } catch (_err) {
      return null;
    }
  }

  function saveSession(session) {
    try {
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(session));
    } catch (_err) {
      // Ignore storage quota errors
    }
  }

  function clearSession() {
    try {
      sessionStorage.removeItem(SESSION_KEY);
    } catch (_err) {
      // Ignore storage errors
    }
  }

  // === Banner / Notification Helpers ===
  function showBanner(message, kind = "error") {
    if (bannerTimer) {
      clearTimeout(bannerTimer);
      bannerTimer = null;
    }
    els.errorBannerText.textContent = String(message || "");
    els.errorBanner.classList.remove("hidden", "is-info");
    if (kind === "info") {
      els.errorBanner.classList.add("is-info");
    }
    bannerTimer = setTimeout(() => {
      hideBanner();
    }, 6000);
  }

  function hideBanner() {
    if (bannerTimer) {
      clearTimeout(bannerTimer);
      bannerTimer = null;
    }
    els.errorBanner.classList.add("hidden");
    els.errorBannerText.textContent = "";
  }

  function setWsStatus(state, label) {
    const pills = [els.landingWsStatus, els.lobbyWsStatus, els.gameWsStatus];
    for (const pill of pills) {
      pill.classList.remove("ws-connected", "ws-connecting", "ws-disconnected");
      pill.classList.add(`ws-${state}`);
      pill.textContent = label;
    }
  }

  // === Clipboard Helper (supports HTTP LAN origins) ===
  async function copyText(text, successLabel) {
    let copied = false;
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        copied = true;
      } catch (_err) {
        copied = false;
      }
    }

    if (!copied) {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "fixed";
      textarea.style.top = "-9999px";
      textarea.style.left = "-9999px";
      document.body.appendChild(textarea);
      textarea.select();
      try {
        copied = document.execCommand("copy");
      } catch (_err) {
        copied = false;
      }
      document.body.removeChild(textarea);
    }

    if (copyTimer) {
      clearTimeout(copyTimer);
      copyTimer = null;
    }
    els.copyFeedback.textContent = copied
      ? successLabel
      : "Copy failed — please copy manually.";
    copyTimer = setTimeout(() => {
      els.copyFeedback.textContent = "";
    }, 2800);
  }

  // === WebSocket Connection & Reconnect ===
  function buildWsUrl() {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}/ws`;
  }

  function stopHeartbeat() {
    if (heartbeatTimer) {
      clearInterval(heartbeatTimer);
      heartbeatTimer = null;
    }
  }

  function startHeartbeat() {
    stopHeartbeat();
    heartbeatTimer = setInterval(() => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        sendMessage({ type: "ping" });
      }
    }, HEARTBEAT_MS);
  }

  function clearReconnectTimer() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  }

  function scheduleReconnect() {
    clearReconnectTimer();
    const delay = Math.min(1000 * Math.pow(2, reconnectAttempt), MAX_RECONNECT_DELAY_MS);
    reconnectAttempt += 1;
    setWsStatus("connecting", "Reconnecting...");
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connectWebSocket();
    }, delay);
  }

  function connectWebSocket() {
    clearReconnectTimer();
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }

    setWsStatus("connecting", "Connecting...");
    let socket;
    try {
      socket = new WebSocket(buildWsUrl());
    } catch (_err) {
      setWsStatus("disconnected", "Disconnected");
      scheduleReconnect();
      return;
    }

    ws = socket;

    socket.addEventListener("open", () => {
      if (ws !== socket) return;
      reconnectAttempt = 0;
      setWsStatus("connected", "Connected");
      startHeartbeat();

      if (pendingAction) {
        const action = pendingAction;
        pendingAction = null;
        sendMessage(action);
      } else {
        const session = loadSession();
        if (session && (isAutoReconnecting || currentState !== null)) {
          isAutoReconnecting = true;
          sendMessage({
            type: "reconnect",
            room_code: session.room_code,
            player_token: session.player_token
          });
        }
      }
    });

    socket.addEventListener("message", (event) => {
      if (ws !== socket) return;
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (_err) {
        return;
      }
      if (!msg || typeof msg !== "object") return;
      handleServerMessage(msg);
    });

    socket.addEventListener("close", () => {
      if (ws !== socket) return;
      stopHeartbeat();
      ws = null;
      setWsStatus("disconnected", "Disconnected");

      if (isLeaving) {
        if (currentState) {
          resetToLanding("You left the room.", "info");
        }
        return;
      }

      const session = loadSession();
      if (session) {
        isAutoReconnecting = true;
        scheduleReconnect();
      } else {
        scheduleReconnect();
      }
    });

    socket.addEventListener("error", () => {
      // Close event handles cleanup and reconnect backoff.
    });
  }

  function sendMessage(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  function sendOrQueueAction(payload) {
    if (!sendMessage(payload)) {
      pendingAction = payload;
      connectWebSocket();
    }
  }

  // === Room Text Chat Helpers ===
  function formatChatTime(timestamp) {
    if (typeof timestamp !== "number" || !Number.isFinite(timestamp)) {
      return "";
    }
    const d = new Date(timestamp);
    if (Number.isNaN(d.getTime())) {
      return "";
    }
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    return `${hh}:${mm}`;
  }

  function clearChatNotice(panelKey) {
    const noticeEl = panelKey === "lobby" ? els.lobbyChatNotice : els.gameChatNotice;
    if (chatNoticeTimers[panelKey]) {
      clearTimeout(chatNoticeTimers[panelKey]);
      chatNoticeTimers[panelKey] = null;
    }
    if (noticeEl) {
      noticeEl.classList.add("hidden");
      noticeEl.textContent = "";
    }
  }

  function showChatNotice(panelKey, message) {
    const noticeEl = panelKey === "lobby" ? els.lobbyChatNotice : els.gameChatNotice;
    if (!noticeEl) return;
    if (chatNoticeTimers[panelKey]) {
      clearTimeout(chatNoticeTimers[panelKey]);
      chatNoticeTimers[panelKey] = null;
    }
    noticeEl.textContent = message;
    noticeEl.classList.remove("hidden");
    chatNoticeTimers[panelKey] = setTimeout(() => {
      clearChatNotice(panelKey);
    }, 3500);
  }

  function clearChatState(nextRoomCode = null) {
    chatState.roomCode = nextRoomCode;
    chatState.messagesById.clear();
    chatState.orderedMessages = [];
    clearChatNotice("lobby");
    clearChatNotice("game");
    if (els.lobbyChatInput) els.lobbyChatInput.value = "";
    if (els.gameChatInput) els.gameChatInput.value = "";
    renderChatPanels({ forceScroll: false });
  }

  function upsertChatMessages(messages, options = {}) {
    const { forceScroll = false } = options;
    if (!Array.isArray(messages) || messages.length === 0) {
      return;
    }

    let changed = false;
    for (const msg of messages) {
      if (!msg || typeof msg !== "object" || typeof msg.id !== "string" || !msg.id) {
        continue;
      }
      const existing = chatState.messagesById.get(msg.id);
      if (
        !existing ||
        existing.seq !== msg.seq ||
        existing.text !== msg.text ||
        existing.sender_name !== msg.sender_name
      ) {
        chatState.messagesById.set(msg.id, msg);
        changed = true;
      }
    }

    if (!changed) return;

    const sorted = Array.from(chatState.messagesById.values()).sort((a, b) => {
      const seqA = typeof a.seq === "number" ? a.seq : 0;
      const seqB = typeof b.seq === "number" ? b.seq : 0;
      if (seqA !== seqB) return seqA - seqB;
      const tsA = typeof a.timestamp === "number" ? a.timestamp : 0;
      const tsB = typeof b.timestamp === "number" ? b.timestamp : 0;
      return tsA - tsB;
    });

    if (sorted.length > MAX_CHAT_HISTORY) {
      const trimmed = sorted.slice(-MAX_CHAT_HISTORY);
      chatState.messagesById.clear();
      for (const item of trimmed) {
        chatState.messagesById.set(item.id, item);
      }
      chatState.orderedMessages = trimmed;
    } else {
      chatState.orderedMessages = sorted;
    }

    renderChatPanels({ forceScroll });
  }

  function renderSingleChatLog(logEl, countEl, roomTagEl, forceScroll) {
    if (!logEl) return;
    const distanceFromBottom = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight;
    const shouldStickToBottom = forceScroll || distanceFromBottom < 48;

    const messages = chatState.orderedMessages;
    const selfId = currentState && currentState.you ? currentState.you.id : null;
    const countLabel = `${messages.length} ${messages.length === 1 ? "msg" : "msgs"}`;
    if (countEl) countEl.textContent = countLabel;
    if (roomTagEl) {
      roomTagEl.textContent = chatState.roomCode || (currentState && currentState.room_code) || "------";
    }

    logEl.textContent = "";
    if (messages.length === 0) {
      const empty = document.createElement("p");
      empty.className = "chat-empty";
      empty.textContent = "No messages yet. Say hello!";
      logEl.appendChild(empty);
      return;
    }

    for (const msg of messages) {
      const isSelf = Boolean(selfId && msg.player_id === selfId);

      const item = document.createElement("div");
      item.className = isSelf ? "chat-item is-self" : "chat-item";

      const meta = document.createElement("div");
      meta.className = "chat-meta";

      const senderWrap = document.createElement("span");
      senderWrap.className = "chat-sender-wrap";

      const sender = document.createElement("span");
      sender.className = "chat-sender";
      sender.textContent = typeof msg.sender_name === "string" && msg.sender_name
        ? msg.sender_name
        : "Player";
      senderWrap.appendChild(sender);

      if (isSelf) {
        const youTag = document.createElement("span");
        youTag.className = "chat-you-tag";
        youTag.textContent = "You";
        senderWrap.appendChild(youTag);
      }

      const time = document.createElement("span");
      time.className = "chat-time";
      time.textContent = formatChatTime(msg.timestamp);

      meta.appendChild(senderWrap);
      meta.appendChild(time);

      const textEl = document.createElement("p");
      textEl.className = "chat-text";
      textEl.textContent = typeof msg.text === "string" ? msg.text : "";

      item.appendChild(meta);
      item.appendChild(textEl);
      logEl.appendChild(item);
    }

    if (shouldStickToBottom) {
      logEl.scrollTop = logEl.scrollHeight;
    }
  }

  function renderChatPanels(options = {}) {
    const { forceScroll = false } = options;
    renderSingleChatLog(els.lobbyChatLog, els.lobbyChatCount, els.lobbyChatRoom, forceScroll);
    renderSingleChatLog(els.gameChatLog, els.gameChatCount, els.gameChatRoom, forceScroll);
  }

  function handleChatSubmit(event, panelKey, inputEl) {
    event.preventDefault();
    if (!inputEl) return;

    const raw = inputEl.value;
    const trimmed = raw.trim();

    if (!trimmed) {
      showChatNotice(panelKey, "Enter a message to send.");
      inputEl.focus();
      return;
    }

    if (trimmed.length > MAX_CHAT_TEXT_LENGTH) {
      showChatNotice(
        panelKey,
        `Chat message must be ${MAX_CHAT_TEXT_LENGTH} characters or fewer.`
      );
      inputEl.focus();
      return;
    }

    const sent = sendMessage({ type: "chat", text: trimmed });
    if (!sent) {
      // Keep the player's typed message intact when disconnected
      showChatNotice(panelKey, "Not connected — reconnect before sending chat.");
      showBanner("Disconnected from room — reconnect before sending chat.", "error");
      return;
    }

    clearChatNotice(panelKey);
    hideBanner();
    inputEl.value = "";
  }

  // === Server Message Handling ===
  function handleServerMessage(msg) {
    switch (msg.type) {
      case "welcome": {
        isAutoReconnecting = false;
        isLeaving = false;
        els.reconnectNotice.classList.add("hidden");
        saveSession({
          room_code: msg.room_code,
          player_id: msg.player_id,
          player_token: msg.player_token
        });
        hideBanner();
        break;
      }

      case "state": {
        isAutoReconnecting = false;
        els.reconnectNotice.classList.add("hidden");
        if (msg.state && typeof msg.state === "object") {
          const nextRoomCode = msg.state.room_code || null;
          if (nextRoomCode !== chatState.roomCode) {
            clearChatState(nextRoomCode);
          }
          currentState = msg.state;
          if (Array.isArray(msg.state.chat_messages)) {
            upsertChatMessages(msg.state.chat_messages, { forceScroll: false });
          } else {
            renderChatPanels({ forceScroll: false });
          }
          renderApp();
        }
        break;
      }

      case "chat": {
        if (msg.message && typeof msg.message === "object") {
          const selfId = currentState && currentState.you ? currentState.you.id : null;
          const isSelf = Boolean(selfId && msg.message.player_id === selfId);
          upsertChatMessages([msg.message], { forceScroll: isSelf });
        }
        break;
      }

      case "left": {
        resetToLanding("You left the room.", "info");
        break;
      }

      case "pong": {
        break;
      }

      case "error": {
        const code = typeof msg.code === "string" ? msg.code : "ERROR";
        const message = typeof msg.message === "string" ? msg.message : "An error occurred.";

        const isTerminalSessionError =
          code === "ROOM_NOT_FOUND" || code === "UNAUTHORIZED";

        if (isTerminalSessionError && (isAutoReconnecting || !currentState)) {
          resetToLanding(message, "error");
          return;
        }

        if (code === "ROOM_NOT_FOUND" && currentState) {
          resetToLanding(message, "error");
          return;
        }

        showBanner(message, "error");
        break;
      }

      default:
        break;
    }
  }

  function resetToLanding(noticeMessage = "", noticeKind = "info") {
    clearReconnectTimer();
    clearSession();
    isAutoReconnecting = false;
    isLeaving = false;
    pendingAction = null;
    pendingWildCardId = null;
    wildPickerMode = null;
    currentState = null;

    resetAnimState(null);
    clearChatState(null);

    els.reconnectNotice.classList.add("hidden");
    closeWildModal();
    els.modalGameover.classList.add("hidden");
    renderApp();

    if (noticeMessage) {
      showBanner(noticeMessage, noticeKind);
    }
  }

  // === Card & Color Formatting ===
  function formatColorLabel(color) {
    switch (color) {
      case "red":
        return "Red";
      case "yellow":
        return "Yellow";
      case "green":
        return "Green";
      case "blue":
        return "Blue";
      case "wild":
        return "Wild";
      default:
        return "Choosing...";
    }
  }

  function getCardVisual(card) {
    const val = card.value;
    switch (val) {
      case "skip":
        return { corner: "⊘", symbol: "⊘", sub: "Skip", label: "Skip" };
      case "reverse":
        return { corner: "⇄", symbol: "⇄", sub: "Reverse", label: "Reverse" };
      case "draw2":
        return { corner: "+2", symbol: "+2", sub: "Draw 2", label: "Draw Two" };
      case "wild":
        return { corner: "W", symbol: "W", sub: "Wild", label: "Wild" };
      case "wild_draw4":
        return { corner: "+4", symbol: "+4", sub: "Wild +4", label: "Wild Draw Four" };
      default:
        return { corner: val, symbol: val, sub: "", label: val };
    }
  }

  function createCardElement(card, options = {}) {
    const { interactive = false, playable = false, dimmed = false, isDrawn = false } = options;
    const tag = interactive ? "button" : "div";
    const el = document.createElement(tag);
    if (interactive) {
      el.type = "button";
    }

    const colorClass = `card-${card.color}`;
    el.className = `uno-card ${colorClass}`;
    if (card.id) {
      el.dataset.cardId = card.id;
    }
    if (interactive) {
      el.classList.add("hand-card-btn");
    }
    if (playable) {
      el.classList.add("is-playable");
    }
    if (dimmed) {
      el.classList.add("is-dimmed");
    }
    if (isDrawn) {
      el.classList.add("is-drawn");
    }

    const visual = getCardVisual(card);
    const colorName = formatColorLabel(card.color);
    const ariaText =
      card.color === "wild"
        ? visual.label
        : `${colorName} ${visual.label}`;
    el.setAttribute("aria-label", playable ? `${ariaText} (playable)` : ariaText);

    const tl = document.createElement("span");
    tl.className = "card-corner card-corner-tl";
    tl.textContent = visual.corner;

    const br = document.createElement("span");
    br.className = "card-corner card-corner-br";
    br.textContent = visual.corner;

    const oval = document.createElement("span");
    oval.className = "card-oval";

    const sym = document.createElement("span");
    sym.className = "card-center-symbol";
    sym.textContent = visual.symbol;
    oval.appendChild(sym);

    if (visual.sub) {
      const sub = document.createElement("span");
      sub.className = "card-center-sub";
      sub.textContent = visual.sub;
      oval.appendChild(sub);
    }

    el.appendChild(tl);
    el.appendChild(oval);
    el.appendChild(br);

    if (isDrawn) {
      const drawnTag = document.createElement("span");
      drawnTag.className = "card-drawn-tag";
      drawnTag.textContent = "Drawn";
      el.appendChild(drawnTag);
    }

    return el;
  }

  function createMiniCardBackElement() {
    const el = document.createElement("div");
    el.className = "uno-card card-back";
    const oval = document.createElement("span");
    oval.className = "card-oval";
    const logo = document.createElement("span");
    logo.className = "card-back-logo";
    logo.textContent = "UNO";
    oval.appendChild(logo);
    el.appendChild(oval);
    return el;
  }

  // === Animation Geometry & Helpers ===
  function safeGetRect(el) {
    if (!el || typeof el.getBoundingClientRect !== "function") return null;
    try {
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width <= 0 || rect.height <= 0) return null;
      return rect;
    } catch (_err) {
      return null;
    }
  }

  function findChildByDatasetAttr(container, attrName, attrVal) {
    if (!container || !attrVal) return null;
    const children = container.children;
    for (let i = 0; i < children.length; i += 1) {
      const child = children[i];
      if (child && child.dataset && child.dataset[attrName] === attrVal) {
        return child;
      }
    }
    return null;
  }

  function spawnFlyingCard(card, fromRect, toRect, animClass, durationMs = 420) {
    if (!fromRect || !toRect) return;
    if (fromRect.width <= 0 || fromRect.height <= 0 || toRect.width <= 0 || toRect.height <= 0) {
      return;
    }

    const overlay = card ? createCardElement(card) : createMiniCardBackElement();
    overlay.classList.add("flying-card-overlay", animClass);
    overlay.setAttribute("aria-hidden", "true");

    const cardWidth = Math.min(82, Math.max(48, fromRect.width));
    const cardHeight = Math.round(cardWidth * 1.46);

    const fromCenterX = fromRect.left + fromRect.width / 2;
    const fromCenterY = fromRect.top + fromRect.height / 2;
    const toCenterX = toRect.left + toRect.width / 2;
    const toCenterY = toRect.top + toRect.height / 2;

    const dx = Math.round(toCenterX - fromCenterX);
    const dy = Math.round(toCenterY - fromCenterY);

    overlay.style.left = `${Math.round(fromCenterX - cardWidth / 2)}px`;
    overlay.style.top = `${Math.round(fromCenterY - cardHeight / 2)}px`;
    overlay.style.width = `${cardWidth}px`;
    overlay.style.height = `${cardHeight}px`;
    overlay.style.setProperty("--fly-dx", `${dx}px`);
    overlay.style.setProperty("--fly-dy", `${dy}px`);

    document.body.appendChild(overlay);

    let cleaned = false;
    const cleanup = () => {
      if (cleaned) return;
      cleaned = true;
      overlay.remove();
    };

    const reducedMotion =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const effectiveDuration = reducedMotion ? 1 : durationMs;

    if (typeof overlay.animate === "function") {
      try {
        const anim = overlay.animate(
          [
            { transform: "translate3d(0, 0, 0) scale(0.95)", opacity: 0.96 },
            { transform: `translate3d(${dx}px, ${dy}px, 0) scale(0.96)`, opacity: 0.25 }
          ],
          {
            duration: effectiveDuration,
            easing: "cubic-bezier(0.22, 1, 0.36, 1)",
            fill: "forwards"
          }
        );
        anim.onfinish = cleanup;
        anim.oncancel = cleanup;
      } catch (_err) {
        // CSS fallback animation still handles motion
      }
    }

    setTimeout(cleanup, effectiveDuration + 80);
  }

  function triggerTableCallout(text) {
    if (!text || !els.tableCallout) return;
    els.tableCallout.textContent = text;
    els.tableCallout.classList.add("is-visible");
    scheduleChannelTimer(
      "callout",
      () => {
        if (els.tableCallout) {
          els.tableCallout.classList.remove("is-visible");
        }
      },
      1400
    );
  }

  function scrollChatLogToBottom(logEl) {
    if (!logEl) return;
    logEl.scrollTop = logEl.scrollHeight;
    if (typeof window.requestAnimationFrame === "function") {
      window.requestAnimationFrame(() => {
        logEl.scrollTop = logEl.scrollHeight;
      });
    }
  }

  // === View Rendering ===
  function showOnlyView(viewEl) {
    const wasHidden = viewEl.classList.contains("hidden");
    els.viewLanding.classList.add("hidden");
    els.viewLobby.classList.add("hidden");
    els.viewGame.classList.add("hidden");
    viewEl.classList.remove("hidden");
    if (wasHidden) {
      if (viewEl === els.viewGame) {
        scrollChatLogToBottom(els.gameChatLog);
      } else if (viewEl === els.viewLobby) {
        scrollChatLogToBottom(els.lobbyChatLog);
      }
    }
  }

  function renderApp() {
    if (!currentState) {
      showOnlyView(els.viewLanding);
      return;
    }

    if (currentState.status === "lobby") {
      if (animTracker.roomCode !== currentState.room_code || animTracker.status !== "lobby") {
        resetAnimState(currentState.room_code);
        animTracker.status = "lobby";
      }
      closeWildModal();
      els.modalGameover.classList.add("hidden");
      showOnlyView(els.viewLobby);
      renderLobby(currentState);
    } else {
      showOnlyView(els.viewGame);
      renderGame(currentState);
    }
  }

  function renderLobby(state) {
    els.lobbyRoomCode.textContent = state.room_code;
    if (els.lobbyChatRoom) {
      els.lobbyChatRoom.textContent = state.room_code;
    }
    const players = Array.isArray(state.players) ? state.players : [];
    els.lobbyPlayerCount.textContent = `${players.length} / 10`;

    els.lobbyPlayersList.textContent = "";
    for (const p of players) {
      const li = document.createElement("li");
      li.className = "player-row";

      const nameSpan = document.createElement("span");
      nameSpan.className = "player-row-name";
      nameSpan.textContent = p.name;

      const badges = document.createElement("div");
      badges.className = "player-row-badges";

      if (state.you && p.id === state.you.id) {
        const youBadge = document.createElement("span");
        youBadge.className = "badge badge-you";
        youBadge.textContent = "You";
        badges.appendChild(youBadge);
      }

      if (p.is_host) {
        const hostBadge = document.createElement("span");
        hostBadge.className = "badge badge-host";
        hostBadge.textContent = "Host";
        badges.appendChild(hostBadge);
      }

      const connBadge = document.createElement("span");
      connBadge.className = p.connected ? "badge badge-online" : "badge badge-offline";
      connBadge.textContent = p.connected ? "Connected" : "Offline";
      badges.appendChild(connBadge);

      li.appendChild(nameSpan);
      li.appendChild(badges);
      els.lobbyPlayersList.appendChild(li);
    }

    const isHost = Boolean(state.you && state.you.is_host);
    const canStart = players.length >= 2 && players.length <= 10;

    if (isHost) {
      els.btnStartGame.classList.remove("hidden");
      els.btnStartGame.disabled = !canStart;
      els.lobbyWaitNote.textContent = canStart
        ? "Ready! Start the game whenever everyone has joined."
        : "Waiting for at least 2 players to start.";
    } else {
      els.btnStartGame.classList.add("hidden");
      const hostPlayer = players.find((p) => p.is_host);
      els.lobbyWaitNote.textContent = hostPlayer
        ? `Waiting for ${hostPlayer.name} to start the game...`
        : "Waiting for the host to start the game...";
    }
  }

  function renderGame(state) {
    if (animTracker.roomCode !== state.room_code) {
      resetAnimState(state.room_code);
    }

    const prev = animTracker;
    const you = state.you || {};
    const players = Array.isArray(state.players) ? state.players : [];
    const hand = Array.isArray(you.hand) ? you.hand : [];
    const isPlaying = state.status === "playing";
    const isYourTurn = isPlaying && state.current_turn_player_id === you.id;
    const playableIds = new Set(Array.isArray(you.playable_card_ids) ? you.playable_card_ids : []);

    // Order opponents clockwise starting after `you`
    const youIndex = players.findIndex((p) => p.id === you.id);
    const orderedOpponents = [];
    if (youIndex >= 0) {
      for (let i = 1; i < players.length; i += 1) {
        orderedOpponents.push(players[(youIndex + i) % players.length]);
      }
    } else {
      for (const p of players) {
        if (p.id !== you.id) orderedOpponents.push(p);
      }
    }

    // === State Diff Detection (BEFORE clearing hand / opponents DOM) ===
    const prevHandSet = new Set(prev.handIds);
    const currHandSet = new Set(hand.map((c) => c.id));
    const topCardId = state.top_card ? state.top_card.id : null;

    const isRematch =
      isPlaying &&
      (prev.status === "finished" ||
        (state.discard_pile_count === 1 &&
          prev.discardCount > 1 &&
          typeof state.last_action === "string" &&
          state.last_action.startsWith("Game started") &&
          state.last_action !== prev.lastAction));

    const isDeal = isPlaying && (prev.status !== "playing" || isRematch);

    const drawnSelfIds =
      !isDeal && prev.status === "playing" && isPlaying
        ? hand.filter((c) => !prevHandSet.has(c.id)).map((c) => c.id)
        : [];
    const drawingOppIds =
      !isDeal && prev.status === "playing" && isPlaying
        ? orderedOpponents
            .filter(
              (opp) =>
                prev.oppCounts[opp.id] !== undefined && opp.card_count > prev.oppCounts[opp.id]
            )
            .map((opp) => opp.id)
        : [];
    const isDraw = drawnSelfIds.length > 0 || drawingOppIds.length > 0;

    const isPlay =
      !isDeal &&
      prev.status === "playing" &&
      (isPlaying || state.status === "finished") &&
      (state.discard_pile_count > prev.discardCount ||
        (Boolean(topCardId) && topCardId !== prev.topCardId));

    // Capture source rectangle BEFORE clearing #hand-cards or #opponents-strip
    let playSourceRect = null;
    if (isPlay) {
      const removedSelfIds = prev.handIds.filter((id) => !currHandSet.has(id));
      if (removedSelfIds.length > 0) {
        const cardBtn = findChildByDatasetAttr(els.handCards, "cardId", removedSelfIds[0]);
        playSourceRect = safeGetRect(cardBtn) || safeGetRect(els.handCards);
      } else {
        const decreasedOpp = orderedOpponents.find(
          (opp) => prev.oppCounts[opp.id] !== undefined && opp.card_count < prev.oppCounts[opp.id]
        );
        const actingOppId = decreasedOpp ? decreasedOpp.id : prev.currentTurnPlayerId;
        const oppEl = findChildByDatasetAttr(els.opponentsStrip, "playerId", actingOppId);
        playSourceRect = safeGetRect(oppEl) || safeGetRect(els.opponentsStrip);
      }
    }

    const drawSourceRect = isDraw ? safeGetRect(els.btnDrawPile) : null;

    // === Header & Active Color Halo ===
    els.gameRoomCode.textContent = state.room_code;
    if (els.gameChatRoom) {
      els.gameChatRoom.textContent = state.room_code;
    }

    const colorAttr = state.active_color || "none";
    els.viewGame.setAttribute("data-active-color", colorAttr);
    if (els.tableCenter) {
      els.tableCenter.setAttribute("data-active-color", colorAttr);
    }

    // === 1. Opponents Strip ===
    const prevOppAnimMap = new Map();
    for (const child of els.opponentsStrip.children) {
      if (child.dataset && child.dataset.playerId) {
        prevOppAnimMap.set(child.dataset.playerId, {
          deal: child.classList.contains("anim-opp-deal"),
          draw: child.classList.contains("anim-opp-draw")
        });
      }
    }

    els.opponentsStrip.textContent = "";
    const drawingOppSet = new Set(drawingOppIds);
    for (const opp of orderedOpponents) {
      const card = document.createElement("div");
      card.className = "opponent-card";
      card.dataset.playerId = opp.id;

      const isOppTurn = isPlaying && state.current_turn_player_id === opp.id;
      if (isOppTurn) {
        card.classList.add("is-turn");
      }
      if (!opp.connected) {
        card.classList.add("is-offline");
      }

      if (isDeal) {
        card.classList.add("anim-opp-deal");
      } else if (drawingOppSet.has(opp.id)) {
        card.classList.add("anim-opp-draw");
      } else {
        const preserved = prevOppAnimMap.get(opp.id);
        if (preserved) {
          if (preserved.deal) card.classList.add("anim-opp-deal");
          if (preserved.draw) card.classList.add("anim-opp-draw");
        }
      }

      const topRow = document.createElement("div");
      topRow.className = "opponent-top";

      const identity = document.createElement("div");
      identity.className = "opponent-identity";

      const avatar = document.createElement("span");
      avatar.className = "opponent-avatar";
      avatar.setAttribute("aria-hidden", "true");
      avatar.textContent = (opp.name || "?").trim().charAt(0).toUpperCase() || "?";

      const nameEl = document.createElement("span");
      nameEl.className = "opponent-name";
      nameEl.textContent = opp.name;

      identity.appendChild(avatar);
      identity.appendChild(nameEl);
      topRow.appendChild(identity);

      const badgesEl = document.createElement("div");
      badgesEl.className = "opponent-badges";

      if (isOppTurn) {
        const turnBadge = document.createElement("span");
        turnBadge.className = "opponent-turn-badge";
        turnBadge.textContent = "TURN";
        badgesEl.appendChild(turnBadge);
      }

      if (opp.called_uno && opp.card_count === 1) {
        const unoBadge = document.createElement("span");
        unoBadge.className = "badge badge-uno";
        unoBadge.textContent = "UNO!";
        badgesEl.appendChild(unoBadge);
      }

      if (!opp.connected) {
        const offBadge = document.createElement("span");
        offBadge.className = "badge badge-offline";
        offBadge.textContent = "Offline";
        badgesEl.appendChild(offBadge);
      }

      topRow.appendChild(badgesEl);
      card.appendChild(topRow);

      const metaRow = document.createElement("div");
      metaRow.className = "opponent-meta";

      const fan = document.createElement("div");
      fan.className = "opponent-card-fan";
      fan.setAttribute("aria-hidden", "true");
      const fanCount = Math.min(5, Math.max(0, Number(opp.card_count) || 0));
      for (let i = 0; i < fanCount; i += 1) {
        const chip = document.createElement("span");
        chip.className = "mini-card-back";
        fan.appendChild(chip);
      }

      const countSpan = document.createElement("span");
      countSpan.textContent = `${opp.card_count} ${opp.card_count === 1 ? "card" : "cards"}`;

      metaRow.appendChild(fan);
      metaRow.appendChild(countSpan);
      card.appendChild(metaRow);

      if (isPlaying && opp.uno_vulnerable) {
        const catchBtn = document.createElement("button");
        catchBtn.type = "button";
        catchBtn.className = "catch-uno-btn";
        catchBtn.textContent = "Catch UNO!";
        catchBtn.addEventListener("click", () => {
          sendMessage({ type: "catch_uno", target_id: opp.id });
        });
        card.appendChild(catchBtn);
      }

      els.opponentsStrip.appendChild(card);
    }

    // === 2. Center Table Meta (Direction & Active Color) ===
    const isClockwise = state.direction !== -1;
    els.directionIcon.textContent = isClockwise ? "↻" : "↺";
    els.directionText.textContent = isClockwise ? "Clockwise" : "Counter-Clockwise";
    if (els.directionPill) {
      els.directionPill.classList.toggle("is-ccw", !isClockwise);
    }

    const activeColor = state.active_color;
    els.activeColorPill.classList.remove(
      "color-red",
      "color-yellow",
      "color-green",
      "color-blue",
      "color-none"
    );
    if (activeColor) {
      els.activeColorPill.classList.add(`color-${activeColor}`);
      els.activeColorText.textContent = `Color: ${formatColorLabel(activeColor)}`;
    } else {
      els.activeColorPill.classList.add("color-none");
      els.activeColorText.textContent = "Color: Choosing...";
    }

    // === 3. Draw & Discard Piles ===
    els.drawPileCount.textContent = String(state.draw_pile_count ?? 0);
    const canDraw = isYourTurn && state.turn_phase === "play";
    els.btnDrawPile.disabled = !canDraw;
    els.btnDrawPile.title = canDraw ? "Draw 1 card" : "Draw pile";

    els.discardPileCount.textContent = String(state.discard_pile_count ?? 0);
    const existingDiscardCard = els.discardPileCard.firstElementChild;
    const discardNeedsReplace =
      isDeal ||
      !state.top_card ||
      !existingDiscardCard ||
      existingDiscardCard.dataset.cardId !== state.top_card.id;

    if (discardNeedsReplace) {
      els.discardPileCard.textContent = "";
      if (state.top_card) {
        const discardEl = createCardElement(state.top_card);
        if (isDeal) {
          discardEl.classList.add("anim-initial-flip");
        } else if (isPlay) {
          discardEl.classList.add("anim-card-land");
        }
        els.discardPileCard.appendChild(discardEl);
      }
    }

    // === 4. Turn Status Banner & Action Log ===
    els.turnStatusBanner.classList.toggle("is-your-turn", isYourTurn);
    const currentPlayer = players.find((p) => p.id === state.current_turn_player_id);
    const currentName = currentPlayer ? currentPlayer.name : "opponent";

    if (state.status === "finished" || state.turn_phase === "game_over") {
      els.turnHeadline.textContent =
        state.winner_id === you.id
          ? "Game Over — You Win!"
          : `Game Over — ${state.winner_name || "Winner"} Wins!`;
    } else if (isYourTurn) {
      if (state.turn_phase === "choose_initial_color") {
        els.turnHeadline.textContent = "Your turn — Choose the starting Wild color!";
      } else if (state.turn_phase === "drawn_card_decision") {
        els.turnHeadline.textContent = "You drew a playable card — Play it or Pass Turn!";
      } else {
        els.turnHeadline.textContent = "It's your turn! Play a matching card or draw.";
      }
    } else if (state.turn_phase === "choose_initial_color") {
      els.turnHeadline.textContent = `Waiting for ${currentName} to choose the starting Wild color...`;
    } else {
      els.turnHeadline.textContent = `Waiting for ${currentName}'s turn...`;
    }

    els.lastActionText.textContent = state.last_action || "";

    els.actionLogList.textContent = "";
    const logEntries = Array.isArray(state.action_log) ? state.action_log : [];
    for (let i = logEntries.length - 1; i >= 0; i -= 1) {
      const li = document.createElement("li");
      li.textContent = logEntries[i];
      els.actionLogList.appendChild(li);
    }

    // === 5. Hand Tray ===
    els.youName.textContent = you.name || "You";
    els.youCardCount.textContent = `${hand.length} ${hand.length === 1 ? "card" : "cards"}`;
    els.youUnoBadge.classList.toggle("hidden", !(you.called_uno && hand.length <= 2));

    const showDrawnControls =
      isYourTurn && state.turn_phase === "drawn_card_decision" && Boolean(you.drawn_card_id);
    els.drawnDecisionControls.classList.toggle("hidden", !showDrawnControls);

    const canCallUno =
      isPlaying &&
      !you.called_uno &&
      ((hand.length === 2 &&
        isYourTurn &&
        (state.turn_phase === "play" || state.turn_phase === "drawn_card_decision")) ||
        hand.length === 1);
    els.btnCallUno.disabled = !canCallUno;

    const handSignature = JSON.stringify({
      isYourTurn,
      turnPhase: state.turn_phase,
      drawnCardId: you.drawn_card_id || null,
      cards: hand.map((c) => [c.id, playableIds.has(c.id)])
    });

    const drawnSelfSet = new Set(drawnSelfIds);
    if (isDeal || handSignature !== lastHandSignature) {
      lastHandSignature = handSignature;

      // Preserve active card draw classes for cards not newly rebuilt without cause
      const existingDrawClasses = new Set();
      for (const child of els.handCards.children) {
        if (child.dataset && child.dataset.cardId && child.classList.contains("anim-card-draw")) {
          existingDrawClasses.add(child.dataset.cardId);
        }
      }

      els.handCards.textContent = "";
      hand.forEach((card, idx) => {
        const isCardPlayable = isYourTurn && playableIds.has(card.id);
        const isDrawnCard = showDrawnControls && card.id === you.drawn_card_id;
        const shouldDim = !isCardPlayable;

        const cardEl = createCardElement(card, {
          interactive: true,
          playable: isCardPlayable,
          dimmed: shouldDim,
          isDrawn: isDrawnCard
        });
        cardEl.setAttribute("role", "listitem");
        cardEl.disabled = !isCardPlayable;

        if (isDeal) {
          cardEl.classList.add("anim-card-deal");
          cardEl.style.setProperty("--deal-index", String(idx));
        } else if (drawnSelfSet.has(card.id) || existingDrawClasses.has(card.id)) {
          cardEl.classList.add("anim-card-draw");
        }

        if (isCardPlayable) {
          cardEl.addEventListener("click", () => {
            handleCardClick(card);
          });
        }

        els.handCards.appendChild(cardEl);
      });
    }

    // === 6. Trigger State-Diffed Animations & Deterministic DOM Hooks ===
    if (isDeal) {
      hideBanner();
      animTracker.seqCounters.deal += 1;
      els.viewGame.setAttribute("data-last-anim", "deal");
      els.viewGame.setAttribute("data-anim-deal-count", String(animTracker.seqCounters.deal));
      els.handCards.classList.add("anim-deal");
      animTracker.matchCount += 1;

      scheduleChannelTimer(
        "deal",
        () => {
          els.handCards.classList.remove("anim-deal");
          for (const cardEl of els.handCards.querySelectorAll(".anim-card-deal")) {
            cardEl.classList.remove("anim-card-deal");
            cardEl.style.removeProperty("--deal-index");
          }
          for (const flipEl of els.discardPileCard.querySelectorAll(".anim-initial-flip")) {
            flipEl.classList.remove("anim-initial-flip");
          }
          for (const oppEl of els.opponentsStrip.querySelectorAll(".anim-opp-deal")) {
            oppEl.classList.remove("anim-opp-deal");
          }
        },
        800
      );
    }

    if (isDraw) {
      animTracker.seqCounters.draw += 1;
      els.viewGame.setAttribute("data-anim-draw-count", String(animTracker.seqCounters.draw));
      if (!isPlay) {
        els.viewGame.setAttribute("data-last-anim", "draw");
      }
      els.btnDrawPile.classList.add("anim-draw-pile");

      if (drawSourceRect) {
        if (drawnSelfIds.length > 0) {
          const targetCard = findChildByDatasetAttr(els.handCards, "cardId", drawnSelfIds[0]);
          const targetRect = safeGetRect(targetCard) || safeGetRect(els.handCards);
          spawnFlyingCard(null, drawSourceRect, targetRect, "anim-fly-draw", 440);
        } else if (drawingOppIds.length > 0) {
          const oppEl = findChildByDatasetAttr(els.opponentsStrip, "playerId", drawingOppIds[0]);
          const targetRect = safeGetRect(oppEl) || safeGetRect(els.opponentsStrip);
          spawnFlyingCard(null, drawSourceRect, targetRect, "anim-fly-draw", 440);
        }
      }

      scheduleChannelTimer(
        "draw",
        () => {
          els.btnDrawPile.classList.remove("anim-draw-pile");
          for (const cardEl of els.handCards.querySelectorAll(".anim-card-draw")) {
            cardEl.classList.remove("anim-card-draw");
          }
          for (const oppEl of els.opponentsStrip.querySelectorAll(".anim-opp-draw")) {
            oppEl.classList.remove("anim-opp-draw");
          }
        },
        520
      );
    }

    if (isPlay) {
      animTracker.seqCounters.play += 1;
      els.viewGame.setAttribute("data-anim-play-count", String(animTracker.seqCounters.play));
      els.viewGame.setAttribute("data-last-anim", "play");
      els.discardPileCard.classList.add("anim-discard-land");

      const discardTargetRect = safeGetRect(els.discardPileCard);
      if (playSourceRect && discardTargetRect) {
        spawnFlyingCard(state.top_card, playSourceRect, discardTargetRect, "anim-fly-play", 420);
      }

      scheduleChannelTimer(
        "play",
        () => {
          els.discardPileCard.classList.remove("anim-discard-land");
          for (const landEl of els.discardPileCard.querySelectorAll(".anim-card-land")) {
            landEl.classList.remove("anim-card-land");
          }
        },
        540
      );
    }

    if (!isDeal && prev.status === "playing") {
      if (isPlaying && state.direction !== prev.direction && els.directionPill) {
        els.directionPill.classList.add("anim-dir-flip");
        scheduleChannelTimer(
          "dir",
          () => {
            if (els.directionPill) {
              els.directionPill.classList.remove("anim-dir-flip");
            }
          },
          560
        );
      }

      const colorChanged = state.active_color !== prev.activeColor;
      const wildPlayed = isPlay && state.top_card && state.top_card.color === "wild";
      if ((colorChanged || wildPlayed) && els.tableCenter) {
        els.tableCenter.classList.add("anim-color-flash");
        scheduleChannelTimer(
          "color",
          () => {
            if (els.tableCenter) {
              els.tableCenter.classList.remove("anim-color-flash");
            }
          },
          600
        );
      }

      let calloutText = "";
      if (typeof state.last_action === "string" && state.last_action !== prev.lastAction) {
        if (/caught|penalty|failed to call uno/i.test(state.last_action)) {
          calloutText = "CAUGHT UNO!";
        } else if (/called uno/i.test(state.last_action)) {
          calloutText = "UNO!";
        }
      }
      if (!calloutText && isPlay && state.top_card) {
        switch (state.top_card.value) {
          case "skip":
            calloutText = "SKIP!";
            break;
          case "reverse":
            calloutText = "REVERSE!";
            break;
          case "draw2":
            calloutText = "DRAW +2!";
            break;
          case "wild_draw4":
            calloutText = "WILD +4!";
            break;
          case "wild":
            calloutText = "WILD!";
            break;
          default:
            break;
        }
      }
      if (calloutText) {
        triggerTableCallout(calloutText);
      }
    }

    // Persist snapshot for next state diff
    const nextOppCounts = {};
    for (const opp of orderedOpponents) {
      nextOppCounts[opp.id] = opp.card_count;
    }
    animTracker.roomCode = state.room_code;
    animTracker.status = state.status;
    animTracker.topCardId = topCardId;
    animTracker.discardCount = state.discard_pile_count ?? 0;
    animTracker.drawCount = state.draw_pile_count ?? 0;
    animTracker.handIds = hand.map((c) => c.id);
    animTracker.oppCounts = nextOppCounts;
    animTracker.lastAction = state.last_action || "";
    animTracker.currentTurnPlayerId = state.current_turn_player_id || null;
    animTracker.direction = state.direction;
    animTracker.activeColor = state.active_color || null;

    // === 7. Modals (Initial Wild Picker, Play Wild Picker, Game Over) ===
    if (isYourTurn && state.turn_phase === "choose_initial_color") {
      openWildModal("choose_initial_color", null);
    } else if (wildPickerMode === "choose_initial_color") {
      closeWildModal();
    } else if (wildPickerMode === "play_card") {
      if (!isYourTurn || !pendingWildCardId || !playableIds.has(pendingWildCardId)) {
        closeWildModal();
      }
    }

    if (state.status === "finished" || state.turn_phase === "game_over") {
      closeWildModal();
      renderGameOverModal(state);
    } else {
      els.modalGameover.classList.add("hidden");
    }
  }

  function renderGameOverModal(state) {
    const youId = state.you ? state.you.id : null;
    const isYouWinner = state.winner_id && state.winner_id === youId;
    els.gameoverWinnerBanner.textContent = isYouWinner
      ? "You Win the Match!"
      : `${state.winner_name || "A player"} Wins the Match!`;

    const players = Array.isArray(state.players) ? [...state.players] : [];
    players.sort((a, b) => a.card_count - b.card_count);

    els.gameoverScores.textContent = "";
    for (const p of players) {
      const li = document.createElement("li");
      li.className = "gameover-score-row";
      if (p.id === state.winner_id) {
        li.classList.add("is-winner");
      }

      const nameSpan = document.createElement("span");
      nameSpan.textContent = p.id === youId ? `${p.name} (You)` : p.name;

      const scoreSpan = document.createElement("span");
      scoreSpan.textContent =
        p.id === state.winner_id
          ? "Winner (0 cards)"
          : `${p.card_count} ${p.card_count === 1 ? "card" : "cards"}`;

      li.appendChild(nameSpan);
      li.appendChild(scoreSpan);
      els.gameoverScores.appendChild(li);
    }

    const canRematch = players.length >= 2;
    els.btnPlayAgain.disabled = !canRematch;
    if (canRematch) {
      els.gameoverRematchNote.classList.add("hidden");
      els.gameoverRematchNote.textContent = "";
    } else {
      els.gameoverRematchNote.classList.remove("hidden");
      els.gameoverRematchNote.textContent =
        "Need at least 2 players in the room to play again.";
    }

    els.modalGameover.classList.remove("hidden");
  }

  // === Wild Modal Helpers ===
  function openWildModal(mode, cardId) {
    wildPickerMode = mode;
    pendingWildCardId = cardId;

    if (mode === "choose_initial_color") {
      els.wildModalTitle.textContent = "Choose Starting Color";
      els.wildModalSubtitle.textContent =
        "The initial discard card is Wild. Pick the starting active color:";
      els.btnWildCancel.classList.add("hidden");
    } else {
      els.wildModalTitle.textContent = "Choose a Color";
      els.wildModalSubtitle.textContent = "Select the new active color for this Wild card:";
      els.btnWildCancel.classList.remove("hidden");
    }

    els.modalWild.classList.remove("hidden");
  }

  function closeWildModal() {
    wildPickerMode = null;
    pendingWildCardId = null;
    els.modalWild.classList.add("hidden");
  }

  // === Player Interactions ===
  function handleCardClick(card) {
    if (!currentState || currentState.status !== "playing") return;
    if (card.color === "wild") {
      openWildModal("play_card", card.id);
      return;
    }
    sendMessage({
      type: "play_card",
      card_id: card.id,
      chosen_color: null
    });
  }

  function getValidatedPlayerName() {
    const name = els.playerNameInput.value.trim();
    if (!name || name.length > 24) {
      showBanner("Please enter a player name between 1 and 24 characters.", "error");
      els.playerNameInput.focus();
      return null;
    }
    return name;
  }

  function handleCreateRoom() {
    const playerName = getValidatedPlayerName();
    if (!playerName) return;
    hideBanner();
    clearSession();
    isAutoReconnecting = false;
    isLeaving = false;
    sendOrQueueAction({
      type: "create_room",
      player_name: playerName
    });
  }

  function handleJoinRoom(event) {
    event.preventDefault();
    const playerName = getValidatedPlayerName();
    if (!playerName) return;

    const roomCode = els.roomCodeInput.value.trim().toUpperCase();
    if (!roomCode) {
      showBanner("Please enter a room code to join.", "error");
      els.roomCodeInput.focus();
      return;
    }

    hideBanner();
    clearSession();
    isAutoReconnecting = false;
    isLeaving = false;
    sendOrQueueAction({
      type: "join_room",
      room_code: roomCode,
      player_name: playerName
    });
  }

  function handleLeaveRoom() {
    isLeaving = true;
    if (!sendMessage({ type: "leave_room" })) {
      resetToLanding("You left the room.", "info");
    }
  }

  // === Event Bindings ===
  function bindEvents() {
    els.errorBannerClose.addEventListener("click", hideBanner);

    els.roomCodeInput.addEventListener("input", () => {
      const pos = els.roomCodeInput.selectionStart;
      els.roomCodeInput.value = els.roomCodeInput.value.toUpperCase().replace(/\s+/g, "");
      if (typeof pos === "number") {
        els.roomCodeInput.setSelectionRange(pos, pos);
      }
    });

    els.btnCreateRoom.addEventListener("click", handleCreateRoom);
    els.landingForm.addEventListener("submit", handleJoinRoom);

    if (els.lobbyChatForm) {
      els.lobbyChatForm.addEventListener("submit", (event) => {
        handleChatSubmit(event, "lobby", els.lobbyChatInput);
      });
    }

    if (els.gameChatForm) {
      els.gameChatForm.addEventListener("submit", (event) => {
        handleChatSubmit(event, "game", els.gameChatInput);
      });
    }

    els.btnCopyCode.addEventListener("click", () => {
      if (!currentState) return;
      copyText(currentState.room_code, "Room code copied!");
    });

    els.btnCopyInvite.addEventListener("click", () => {
      if (!currentState) return;
      const inviteUrl = `${window.location.origin}/?room=${encodeURIComponent(currentState.room_code)}`;
      copyText(inviteUrl, "Invite link copied!");
    });

    els.btnStartGame.addEventListener("click", () => {
      sendMessage({ type: "start_game" });
    });

    els.btnLobbyLeave.addEventListener("click", handleLeaveRoom);
    els.btnGameLeave.addEventListener("click", handleLeaveRoom);
    els.btnGameoverLeave.addEventListener("click", handleLeaveRoom);

    els.btnDrawPile.addEventListener("click", () => {
      sendMessage({ type: "draw_card" });
    });

    els.btnPlayDrawn.addEventListener("click", () => {
      if (!currentState || !currentState.you || !currentState.you.drawn_card_id) return;
      const drawnId = currentState.you.drawn_card_id;
      const hand = Array.isArray(currentState.you.hand) ? currentState.you.hand : [];
      const drawnCard = hand.find((c) => c.id === drawnId);
      if (drawnCard) {
        handleCardClick(drawnCard);
      }
    });

    els.btnPassTurn.addEventListener("click", () => {
      sendMessage({ type: "pass_turn" });
    });

    els.btnCallUno.addEventListener("click", () => {
      sendMessage({ type: "call_uno" });
    });

    const colorBtns = els.modalWild.querySelectorAll(".wild-choice-btn");
    for (const btn of colorBtns) {
      btn.addEventListener("click", () => {
        const chosenColor = btn.dataset.color;
        if (!chosenColor) return;

        if (wildPickerMode === "choose_initial_color") {
          sendMessage({
            type: "choose_initial_color",
            color: chosenColor
          });
          closeWildModal();
        } else if (wildPickerMode === "play_card" && pendingWildCardId) {
          sendMessage({
            type: "play_card",
            card_id: pendingWildCardId,
            chosen_color: chosenColor
          });
          closeWildModal();
        }
      });
    }

    els.btnWildCancel.addEventListener("click", () => {
      if (wildPickerMode === "play_card") {
        closeWildModal();
      }
    });

    els.modalWild.addEventListener("click", (event) => {
      if (event.target === els.modalWild && wildPickerMode === "play_card") {
        closeWildModal();
      }
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && wildPickerMode === "play_card") {
        closeWildModal();
      }
    });

    els.btnPlayAgain.addEventListener("click", () => {
      sendMessage({ type: "play_again" });
    });
  }

  // === Initialization ===
  function init() {
    bindEvents();

    const params = new URLSearchParams(window.location.search);
    const urlRoom = (params.get("room") || "").trim().toUpperCase();
    if (urlRoom) {
      els.roomCodeInput.value = urlRoom;
    }

    const savedSession = loadSession();
    if (savedSession && (!urlRoom || savedSession.room_code === urlRoom)) {
      isAutoReconnecting = true;
      els.reconnectNotice.classList.remove("hidden");
    } else if (urlRoom && savedSession && savedSession.room_code !== urlRoom) {
      // User opened an explicit invite link to a different room.
      clearSession();
    }

    renderChatPanels({ forceScroll: false });
    renderApp();
    connectWebSocket();
  }

  init();
})();
