# Sourced: EC2 Instance Connect SSH to kv-app instances by Name tag (same key-push pattern as run-bench.sh).
# The caller must run ec2_ssh_close on exit: it closes the shared connections and removes the throwaway key.
EC2_SSH_USER=ec2-user
EC2_SSH_PERSIST_S=300
EC2_SSH_DIR=$(mktemp -d)
ssh-keygen -q -t ed25519 -N '' -f "$EC2_SSH_DIR/key"
EC2_SSH_OPTS=(-i "$EC2_SSH_DIR/key" -o IdentitiesOnly=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null
  -o LogLevel=ERROR -o ConnectTimeout=10 -o ServerAliveInterval=30
  -o ControlMaster=auto -o "ControlPath=$EC2_SSH_DIR/%h" -o "ControlPersist=$EC2_SSH_PERSIST_S")

ec2_lookup() { # <Name tag> -> "<instance id> <public ip>", cached per run
  local cache="$EC2_SSH_DIR/$1.host"
  if [ ! -s "$cache" ]; then
    aws ec2 describe-instances --region "$AWS_REGION" \
      --filters "Name=tag:Name,Values=$1" Name=tag:Project,Values=capstone-kv Name=instance-state-name,Values=running \
      --query 'Reservations[0].Instances[0].[InstanceId,PublicIpAddress]' --output text > "$cache"
  fi
  read -r id ip < "$cache"
  [ -n "$id" ] && [ "$id" != None ] || { echo "instance $1 not running" >&2; rm -f "$cache"; return 1; }
  echo "$id $ip"
}

ec2_ssh() { # <Name tag> <remote command...>
  local host id ip
  host=$(ec2_lookup "$1") || return 1
  read -r id ip <<<"$host"
  shift
  # The pushed key is valid for 60 s; an open shared connection needs no new push.
  if ! ssh "${EC2_SSH_OPTS[@]}" -O check "$EC2_SSH_USER@$ip" 2>/dev/null; then
    aws ec2-instance-connect send-ssh-public-key --region "$AWS_REGION" --instance-id "$id" \
      --instance-os-user "$EC2_SSH_USER" --ssh-public-key "file://$EC2_SSH_DIR/key.pub" >/dev/null
  fi
  ssh "${EC2_SSH_OPTS[@]}" "$EC2_SSH_USER@$ip" "$@"
}

ec2_ssh_close() {
  local sock
  for sock in "$EC2_SSH_DIR"/*; do
    [ -S "$sock" ] && ssh -o "ControlPath=$sock" -O exit dummy 2>/dev/null
  done
  rm -rf "$EC2_SSH_DIR"
}
