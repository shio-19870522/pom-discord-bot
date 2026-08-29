# pom-discord-bot

Discord AI bot "ぽむ" for Railway.

Secrets are configured in Railway Variables, not committed to GitHub.

Required variables:
- DISCORD_TOKEN
- OPENAI_API_KEY
- DB_PATH=/data/feri_memory.db

For persistent memory, mount a Railway Volume at /data.
