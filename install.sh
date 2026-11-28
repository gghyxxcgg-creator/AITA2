#!/usr/bin/env bash
# One-time setup on an Ubuntu cloud server. Run as:  bash install.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
DIR="$PWD"

sudo apt-get update
sudo apt-get install -y python3-venv ffmpeg fonts-dejavu-core nano cron
# Small servers need swap space to render video.
if [ "$(awk '/MemTotal/ {print $2}' /proc/meminfo)" -lt 2000000 ] && [ ! -f /swapfile ]; then
  sudo fallocate -l 2G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
fi
python3 -m venv venv
venv/bin/pip install piper-tts requests
mkdir -p voices stories
venv/bin/python -m piper.download_voices en_US-lessac-medium --data-dir voices
if [ -f story.txt ]; then mv story.txt stories/01-wedding-cake.txt; fi

if [ ! -f keys.env ]; then
  cat > keys.env <<'KEYS'
GEMINI_API_KEY=""
BUFFER_API_KEY=""
CLOUDINARY_CLOUD_NAME=""
CLOUDINARY_UPLOAD_PRESET=""
# no = save drafts in Buffer for testing. yes = publish automatically.
POST_LIVE="no"
KEYS
  chmod 600 keys.env
fi

cat > run.sh <<'RUN'
#!/usr/bin/env bash
cd "$(dirname "$(readlink -f "$0")")"
set -a; . ./keys.env; set +a
date
venv/bin/python aita.py --post
RUN

# 5 videos a day, UTC hours. In winter that is 9am, noon, 3, 6 and 9pm Central.
# flock stops two runs from overlapping.
LINE="17 0,3,15,18,21 * * * flock -n '$DIR/bot.lock' bash '$DIR/run.sh' >> '$DIR/bot.log' 2>&1"
{ crontab -l 2>/dev/null | grep -vF "$DIR/run.sh" || true; echo "$LINE"; } | crontab -

echo "Installed. Next: nano keys.env   then: bash run.sh"
