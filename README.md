# UNO Multiplayer

A self-contained, real-time multiplayer **UNO** web game built with zero third-party dependencies — using only the Python standard library on the backend and vanilla HTML5/CSS3/ES6 JavaScript on the frontend. Friends on separate laptops, phones, or tablets on the same network can join and play together immediately with no build step or internet/CDN requirements.

### Highlights

- **Visual Showcase Table & Card Animations**: Casino-felt table design with active-color ambient halo, crisp layered UNO cards, action callouts, and distinct deal, draw, and play animations across desktop and mobile (`>= 360px`).
- **Real-Time Room Text Chat**: Built-in room-scoped chat available in both the lobby and active gameplay, synchronized over WebSockets with sender identity, safe plain-text rendering, and history across reconnects and rematches.

## Requirements

- **Python >= 3.10**
- A modern web browser on each player's device (desktop or mobile, `>= 360px` width)

## Quick Start

Start the server from the project root:

```bash
python3 -m uno_game
```

(`uv run python -m uno_game` also works.)

By default, the server listens on `0.0.0.0:8000` and prints the local and LAN URLs in the terminal.

### Optional Host & Port Configuration

You can customize the bind address and port using CLI flags or environment variables:

```bash
python3 -m uno_game --host 0.0.0.0 --port 8080
```

Supported options:
- `--host` / `UNO_HOST`: Bind address (default: `0.0.0.0`)
- `--port` / `UNO_PORT` / `PORT`: TCP port (default: `8000`)

## Playing Over the Internet (Deploy to Render)

Live showcase deployment: **[https://uno-bq3h.onrender.com](https://uno-bq3h.onrender.com)** (Render service `uno`).

This repository includes `render.yaml` and a `Dockerfile` for zero-dependency cloud hosting:

1. Push this repository to GitHub (private or public).
2. Sign in to [Render](https://render.com) and click **New → Blueprint** (or **New → Web Service**).
3. Select this repository (`uno-multiplayer-game`).
   - With **Blueprint**, Render reads `render.yaml` automatically (service name `uno`, `python3 -m uno_game --host 0.0.0.0 --port $PORT`, health check `/api/health`, free plan).
   - With **Web Service**, choose **Python 3** (build command empty, start command `python3 -m uno_game --host 0.0.0.0 --port $PORT`) or **Docker** (uses `Dockerfile`).
4. Once deployed, share your `https://*.onrender.com` URL (such as `https://uno-bq3h.onrender.com`) or use the **Copy Invite Link** button inside a lobby with friends anywhere.

> **Notes**:
> - Keep the service at **1 instance** because active rooms are stored in server memory.
> - On Render's free tier, idle services spin down after inactivity; the first request wakes it back up in ~30–60 seconds (and clears any idle in-memory rooms).

### Running with Docker

```bash
docker build -t uno-multiplayer-game .
docker run --rm -p 8000:8000 uno-multiplayer-game
```

## Playing Across Separate Devices (LAN / Same Wi-Fi)

1. **Start the server** on the host computer with `python3 -m uno_game`.
2. **Note the LAN URL** printed by the server (for example, `http://192.168.1.42:8000`), or open `http://localhost:8000` on the host machine.
3. **Create a room**: Enter your name and click **Create New Room**.
4. **Invite friends**:
   - Click **Copy Invite Link** to copy a direct URL like `http://192.168.1.42:8000/?room=ABC123` (opening it automatically pre-fills the room code), **or**
   - Share the **6-character Room Code** so friends can enter it on the landing page and click **Join Room**.
5. **Start playing**: Once 2 to 10 players are in the lobby, the host clicks **Start Game**.
6. **Refresh-safe sessions**: Your active room session is stored in `sessionStorage`, so refreshing a browser tab automatically reconnects you to your seat without exposing any other player's hidden hand.

> **Firewall / Port 8000 Note**: If players on other devices on your network cannot load the page, make sure inbound TCP traffic on port `8000` (or your custom `--port`) is allowed through the host computer's firewall and that all devices are on the same network/Wi-Fi.

## Standard UNO Rules Summary

- **108-Card Deck**:
  - 4 colors (`red`, `yellow`, `green`, `blue`), each with one `0`, two each of `1`–`9`, two `Skip`, two `Reverse`, and two `Draw Two` (`+2`).
  - 4 `Wild` cards and 4 `Wild Draw Four` (`+4`) cards.
- **Dealing & First Card**: Each player is dealt 7 cards. One initial card is flipped onto the discard pile (if `Wild Draw Four` is flipped, it is returned and reshuffled). Initial action cards (`Skip`, `Reverse`, `Draw Two`, `Wild`) apply their standard starting effects.
- **Playing Cards**: On your turn, play a card matching the active color, number, or symbol — or play a `Wild` card anytime.
- **Strict Wild Draw Four Legality**: A `Wild Draw Four` may only be played when you hold **no cards matching the current active color**.
- **Action Cards**:
  - **Skip (`⊘`)**: Skips the next player's turn.
  - **Reverse (`⇄`)**: Reverses turn direction; in a 2-player game, acts as a **Skip** so the current player goes again.
  - **Draw Two (`+2`)**: Next player draws 2 cards and loses their turn.
  - **Wild (`W`)**: Choose the new active color (`Red`, `Yellow`, `Green`, or `Blue`).
  - **Wild Draw Four (`+4`)**: Choose the new active color; the next player draws 4 cards and loses their turn.
- **Drawing & Reshuffling**: If you have no play (or choose to draw), click the draw pile to draw 1 card. If the drawn card is playable, you can choose **Play Drawn Card** or **Pass Turn**. When the draw pile runs out, the discard pile (except the top card) is automatically reshuffled into a new draw pile.
- **UNO! & Catch UNO!**: Press **UNO!** when playing down to 1 card (proactively at 2 cards on your turn, or at 1 card before being caught). If a player sits at 1 card without calling UNO, any opponent can click **Catch UNO!** to force a 2-card penalty draw.
- **Winning & Rematch**: The first player to empty their hand wins! From the Game Over dialog, click **Play Again** to start a fresh match in the same room.

## Running Tests

Run the full automated test suite using Python's built-in `unittest` runner:

```bash
python3 -m unittest discover -s tests -v
```

Syntax / bytecode compile check:

```bash
python3 -m compileall -q uno_game tests
```

## Project Structure

```text
uno_game/
  __init__.py
  __main__.py          # CLI entrypoint (`python3 -m uno_game`)
  models.py            # Card/player models and 108-card deck constants
  engine.py            # Standard UNO rules engine & sanitized player views
  rooms.py             # Room lifecycle, host management, tokens & reconnects
  ws.py                # Pure-stdlib RFC 6455 WebSocket codec
  server.py            # Async HTTP/1.1 + WebSocket single-port server
  static/
    index.html         # Self-contained SPA markup (Landing, Lobby, Table, Modals)
    styles.css         # Responsive desktop/mobile styling (>= 360px)
    app.js             # WebSocket client, XSS-safe DOM rendering & session handling
tests/
  test_engine.py              # UNO rules unit tests
  test_multiplayer.py         # Multi-client WebSocket & hidden-state isolation tests
  test_e2e.py                 # Full match, rematch, and HTTP static serving tests
  test_chat.py                # Room chat validation, WebSocket broadcast & isolation tests
  test_browser_showcase.py    # Headless browser animation, chat XSS & responsive layout tests
  test_regression.py          # Core regression checks
  test_regression_showcase.py # Showcase UI, animation & chat regression checks
```
