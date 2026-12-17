#!/usr/bin/env bash
# Provision a single EC2 host for the Delta India BTC paper trader.
# Creates: key pair (local private key), security group open only to your IP on 22,
# and an Ubuntu 24.04 instance prepared for the systemd service in deploy/.
set -euo pipefail

REGION="${AWS_REGION:-ap-south-1}"
INSTANCE_TYPE="${INSTANCE_TYPE:-t3.micro}"
NAME="${NAME:-tiger-brain-paper}"
KEY_NAME="${KEY_NAME:-$NAME}"
KEY_PATH="${KEY_PATH:-$HOME/.ssh/$NAME.pem}"
VOLUME_GB="${VOLUME_GB:-20}"
VPC_ID="${VPC_ID:-}"
SSH_CIDR="${SSH_CIDR:-}"

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

command -v aws >/dev/null 2>&1 || die "aws CLI not found. Install AWS CLI v2 first."
aws sts get-caller-identity --region "$REGION" >/dev/null 2>&1 \
  || die "AWS credentials are not configured. Run 'aws configure' or export AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY."

running="$(aws ec2 describe-instances --region "$REGION" \
  --filters "Name=tag:Name,Values=$NAME" "Name=instance-state-name,Values=pending,running,stopping" \
  --query 'Reservations[].Instances[].InstanceId' --output text)"
[ -z "$running" ] || die "an instance tagged Name=$NAME already exists ($running). Reuse it or set NAME=<other>."

ami="$(aws ssm get-parameter --region "$REGION" \
  --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id \
  --query Parameter.Value --output text)"

if [ -z "$VPC_ID" ]; then
  VPC_ID="$(aws ec2 describe-vpcs --region "$REGION" --filters Name=is-default,Values=true \
    --query 'Vpcs[0].VpcId' --output text)"
  [ "$VPC_ID" != "None" ] || die "no default VPC in $REGION. Pass VPC_ID=<vpc> explicitly."
fi

sg_id="$(aws ec2 describe-security-groups --region "$REGION" \
  --filters "Name=group-name,Values=$NAME-sg" "Name=vpc-id,Values=$VPC_ID" \
  --query 'SecurityGroups[0].GroupId' --output text)"
if [ -z "$sg_id" ] || [ "$sg_id" = "None" ]; then
  sg_id="$(aws ec2 create-security-group --region "$REGION" \
    --group-name "$NAME-sg" --vpc-id "$VPC_ID" \
    --description "Paper trader: SSH from operator IP only, outbound HTTPS" \
    --query GroupId --output text)"
  # A new group may carry the default all-traffic ingress rule; drop it.
  aws ec2 revoke-security-group-ingress --region "$REGION" --group-id "$sg_id" \
    --ip-permissions "IpProtocol=-1,IpRanges=[{CidrIp=0.0.0.0/0}]" >/dev/null 2>&1 || true
fi

if [ -z "$SSH_CIDR" ]; then
  SSH_CIDR="$(curl -fsS --max-time 10 https://checkip.amazonaws.com | tr -d '\n')/32" \
    || die "cannot detect your public IP. Pass SSH_CIDR=<your-ip>/32 explicitly."
fi
aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$sg_id" \
  --ip-permissions "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$SSH_CIDR,Description=operator-ssh}]" \
  >/dev/null 2>&1 || true

if [ ! -f "$KEY_PATH" ]; then
  if aws ec2 describe-key-pairs --region "$REGION" --key-names "$KEY_NAME" >/dev/null 2>&1; then
    die "key pair $KEY_NAME exists in AWS but $KEY_PATH is missing. Recover the key or set KEY_NAME=<new>."
  fi
  mkdir -p "$(dirname "$KEY_PATH")"
  ( umask 077; aws ec2 create-key-pair --region "$REGION" --key-name "$KEY_NAME" \
      --query KeyMaterial --output text > "$KEY_PATH" )
  chmod 600 "$KEY_PATH"
  printf 'created key pair %s -> %s\n' "$KEY_NAME" "$KEY_PATH"
fi

user_data="$(cat <<'USER_DATA'
#!/bin/bash
set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3-venv python3-pip git ca-certificates
timedatectl set-timezone Asia/Kolkata
USER_DATA
)"

instance_id="$(aws ec2 run-instances --region "$REGION" \
  --image-id "$ami" \
  --instance-type "$INSTANCE_TYPE" \
  --key-name "$KEY_NAME" \
  --security-group-ids "$sg_id" \
  --user-data "$user_data" \
  --metadata-options "HttpEndpoint=enabled,HttpTokens=required" \
  --block-device-mappings "DeviceName=/dev/sda1,Ebs={VolumeSize=$VOLUME_GB,VolumeType=gp3,DeleteOnTermination=true,Encrypted=true}" \
  --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME},{Key=app,Value=tiger-brain-delta-india}]" \
  --query 'Instances[0].InstanceId' --output text)"

printf 'launched %s, waiting for boot...\n' "$instance_id"
aws ec2 wait instance-running --region "$REGION" --instance-ids "$instance_id"
aws ec2 wait instance-status-ok --region "$REGION" --instance-ids "$instance_id"

read -r public_ip subnet_id <<<"$(aws ec2 describe-instances --region "$REGION" --instance-ids "$instance_id" \
  --query 'Reservations[0].Instances[0].[PublicIpAddress,SubnetId]' --output text)"

[ "$public_ip" != "None" ] || die "instance has no public IP. Use a public subnet or reach it over SSM/VPN."

cat <<SUMMARY

Instance ready
  region        : $REGION
  instance id   : $instance_id
  instance type : $INSTANCE_TYPE
  public IP     : $public_ip
  subnet        : $subnet_id
  security grp  : $sg_id (SSH from $SSH_CIDR only)
  ssh key       : $KEY_PATH

Next steps
  1. Add repository secrets in Aslamrajput/tiger-brain-delta-india:
       EC2_HOST    = $public_ip
       EC2_USER    = ubuntu
       EC2_SSH_KEY = contents of $KEY_PATH
  2. Actions -> "Deploy and run BTC paper scan" -> Run workflow -> mode: service
  3. On the host: journalctl -u tiger-brain-paper -f

SSH          : ssh -i $KEY_PATH ubuntu@$public_ip
Stop billing : aws ec2 terminate-instances --region $REGION --instance-ids $instance_id
SUMMARY
