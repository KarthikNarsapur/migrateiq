#!/bin/bash
# User data for a temporary self-hosted GitHub Actions runner on Ubuntu 24.04 (x86_64).
# docs/self-hosted-runners.md has the steps. It holds no secret: the runner is
# registered by hand afterwards.
set -euo pipefail

apt-get -o DPkg::Lock::Timeout=300 update
DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -y \
  curl gh git jq tar unzip xxd
snap install aws-cli --classic

# An automatic system update must not restart the runner in the middle of a job.
install -d -m 0755 /etc/needrestart/conf.d
cat > /etc/needrestart/conf.d/actions_runner.conf <<'NEEDRESTART'
$nrconf{override_rc}{qr(^actions\.runner\..+\.service$)} = 0;
NEEDRESTART

# No sudo rights: a job cannot change this script's files. It can still change the runner's own
# folder, so the cleaning below is hygiene and no protection against a malicious package.
useradd --create-home --shell /bin/bash runner
install -d -m 0755 /opt/migrateiq
install -d -o runner -g runner -m 0700 /home/runner/actions-runner

# GitHub's machines are new for every job. This removes what an earlier job left:
# checkouts, Terraform plans, installed tools and packages, and caches.
cat > /opt/migrateiq/clean.sh <<'CLEAN'
#!/bin/bash
set -uo pipefail
work=/home/runner/actions-runner/_work
rm -rf "$work/_tool" /home/runner/.cache /home/runner/.npm /home/runner/.local \
  /home/runner/.config /home/runner/.aws /home/runner/.terraform.d /home/runner/.semgrep \
  /home/runner/snap
find /tmp -mindepth 1 -maxdepth 1 -user runner -exec rm -rf {} +
if [ -d "$work/migrateiq/migrateiq" ]; then
  find "$work/migrateiq/migrateiq" -mindepth 1 -delete
fi
CLEAN

# Stops the server after 60 minutes without a job.
cat > /opt/migrateiq/idle-stop.sh <<'IDLE'
#!/bin/bash
set -euo pipefail
last=/run/migrateiq-last-job # /run is empty after a start, so the 60 minutes begin again
if [ ! -e "$last" ] || pgrep -u runner -f Runner.Worker > /dev/null; then
  touch "$last"
fi
if [ $(($(date +%s) - $(stat -c %Y "$last"))) -ge 3600 ]; then
  shutdown -h now
fi
IDLE
chmod 0755 /opt/migrateiq/clean.sh /opt/migrateiq/idle-stop.sh

cat > /etc/systemd/system/migrateiq-idle-stop.service <<'UNIT'
[Unit]
Description=Stop this server when no job has run for 60 minutes

[Service]
Type=oneshot
ExecStart=/opt/migrateiq/idle-stop.sh
UNIT
cat > /etc/systemd/system/migrateiq-idle-stop.timer <<'UNIT'
[Unit]
Description=Check every 5 minutes whether this server is idle

[Timer]
OnBootSec=1min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now migrateiq-idle-stop.timer

touch /opt/migrateiq/ready
