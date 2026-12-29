(() => {
  "use strict";

  const SESSION_KEY = "uno_session_v1";
  const HEARTBEAT_MS = 20000;
  const MAX_RECONNECT_DELAY_MS = 10000;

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

    gameRoomCode: document.getElementById("game-room-code"),
    gameWsStatus: document.getElementById("game-ws-status"),
    btnGameLeave: document.getElementById("btn-game-leave"),
    opponentsStrip: document.getElementById("opponents-strip"),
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
  let reconnectAttempt = 0;

  let currentState = null;
  let pendingAction = null;
  let pendingWildCardId = null;
  let wildPickerMode = null; // "play_card" | "choose_initial_color" | null
  let isAutoReconnecting = false;
  let isLeaving = false;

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
          currentState = msg.state;
          renderApp();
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

  // === View Rendering ===
  function showOnlyView(viewEl) {
    els.viewLanding.classList.add("hidden");
    els.viewLobby.classList.add("hidden");
    els.viewGame.classList.add("hidden");
    viewEl.classList.remove("hidden");
  }

  function renderApp() {
    if (!currentState) {
      showOnlyView(els.viewLanding);
      return;
    }

    if (currentState.status === "lobby") {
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
    const you = state.you || {};
    const players = Array.isArray(state.players) ? state.players : [];
    const isPlaying = state.status === "playing";
    const isYourTurn = isPlaying && state.current_turn_player_id === you.id;
    const playableIds = new Set(Array.isArray(you.playable_card_ids) ? you.playable_card_ids : []);

    els.gameRoomCode.textContent = state.room_code;

    // 1. Opponents strip (players excluding `you`, preserving seat order starting after `you`)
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

    els.opponentsStrip.textContent = "";
    for (const opp of orderedOpponents) {
      const card = document.createElement("div");
      card.className = "opponent-card";
      if (isPlaying && state.current_turn_player_id === opp.id) {
        card.classList.add("is-turn");
      }
      if (!opp.connected) {
        card.classList.add("is-offline");
      }

      const topRow = document.createElement("div");
      topRow.className = "opponent-top";

      const nameEl = document.createElement("span");
      nameEl.className = "opponent-name";
      nameEl.textContent = opp.name;
      topRow.appendChild(nameEl);

      const badgesEl = document.createElement("div");
      badgesEl.className = "opponent-badges";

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

      const countSpan = document.createElement("span");
      countSpan.textContent = `${opp.card_count} ${opp.card_count === 1 ? "card" : "cards"}`;
      metaRow.appendChild(countSpan);

      if (isPlaying && state.current_turn_player_id === opp.id) {
        const turnTag = document.createElement("span");
        turnTag.textContent = "Turn";
        turnTag.style.color = "#fde047";
        turnTag.style.fontWeight = "700";
        metaRow.appendChild(turnTag);
      }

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

    // 2. Center Table Meta (Direction & Active Color)
    const isClockwise = state.direction !== -1;
    els.directionIcon.textContent = isClockwise ? "↻" : "↺";
    els.directionText.textContent = isClockwise ? "Clockwise" : "Counter-Clockwise";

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

    // 3. Draw & Discard Piles
    els.drawPileCount.textContent = String(state.draw_pile_count ?? 0);
    const canDraw = isYourTurn && state.turn_phase === "play";
    els.btnDrawPile.disabled = !canDraw;
    els.btnDrawPile.title = canDraw ? "Draw 1 card" : "Draw pile";

    els.discardPileCount.textContent = String(state.discard_pile_count ?? 0);
    els.discardPileCard.textContent = "";
    if (state.top_card) {
      els.discardPileCard.appendChild(createCardElement(state.top_card));
    }

    // 4. Turn Status Banner & Action Log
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

    // 5. Hand Tray
    const hand = Array.isArray(you.hand) ? you.hand : [];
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

    els.handCards.textContent = "";
    for (const card of hand) {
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

      if (isCardPlayable) {
        cardEl.addEventListener("click", () => {
          handleCardClick(card);
        });
      }

      els.handCards.appendChild(cardEl);
    }

    // 6. Modals (Initial Wild Picker, Play Wild Picker, Game Over)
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

    renderApp();
    connectWebSocket();
  }

  init();
})();
