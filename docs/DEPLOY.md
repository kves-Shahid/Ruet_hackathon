# Deploying to the VPS (do this before 10:00 PM)

Target: Ubuntu VPS with Docker and the Compose plugin, a domain whose DNS **A record**
points at the VPS, and ports 80/443 open. Sizing: 2 vCPU / 4 GB is enough without Qwen;
4 vCPU / 8 GB with Qwen.

## 1. First install (about 10 minutes)

```bash
sudo mkdir -p /opt/nightwatch && sudo chown $USER /opt/nightwatch
git clone https://github.com/kves-Shahid/Ruet_hackathon.git /opt/nightwatch
cd /opt/nightwatch

# Secrets live outside git and outside the image.
mkdir -p secrets && chmod 700 secrets
printf 'GROQ_API_KEY=%s\n' 'PASTE_KEY_HERE' > secrets/groq.env && chmod 600 secrets/groq.env

# Your domain (Caddy gets the HTTPS certificate automatically).
echo "DOMAIN=nightwatch.example.com" > .env

docker compose build api
docker compose up -d proxy api          # Qwen not started yet
curl -s https://nightwatch.example.com/health        # -> {"status":"ok"}
```

## 2. Verify the live URL exactly like the grader would

```bash
python3 tools/http_replay.py https://nightwatch.example.com --order grader
python3 tools/http_replay.py https://nightwatch.example.com --order reversed
python3 tools/http_replay.py https://nightwatch.example.com --order duplicates
```

Each run uses a fresh session id, prints every response and the worst latency, and
exits 0 on PASS. Night 0's recorded translation is preloaded, so this also works before
the key is set. Then check one **live** compile: watch `docker compose logs -f api`
while running a replay of a night whose rules are not recorded.

## 3. Optional: Qwen audit (off the request path)

```bash
docker compose up -d ollama
docker compose exec ollama ollama pull qwen3:0.6b
docker compose restart api
```

If Ollama misbehaves: `OLLAMA_BASE_URL= docker compose up -d api` disables it; answers do
not change.

## 4. MCP over SSH (no public port)

MCP client config (Claude Code / Claude Desktop):

```json
{"mcpServers": {"night-watch": {"command": "ssh",
  "args": ["-T", "deploy@YOUR_VPS", "docker", "compose", "--project-directory", "/opt/nightwatch",
           "run", "--rm", "-T", "--no-deps", "mcp"]}}}
```

## 5. Submit (before 10:00 PM)

* Base URL: `https://nightwatch.example.com`
* Repository: https://github.com/kves-Shahid/Ruet_hackathon (make it public, or share it
  with the organizers)
* Commit hash of the deployed version: `git -C /opt/nightwatch rev-parse HEAD`

## 6. After 10:00 PM: hands off until 14 Dec, 10:00 PM

* Do **not** redeploy, rebuild, `git pull` or change `.env`. Changing the deployment after
  the deadline scores zero. The deploy workflow refuses to run after the lock.
* `restart: unless-stopped` brings containers back after a reboot. Enable Docker on boot:
  `sudo systemctl enable docker`.
* Keep the Groq account funded until 14 Dec.
* Watching is fine: `docker compose ps`, `docker compose logs --tail 50 api`.
* A restart loses in-progress nights (state is in memory), so avoid restarts.
