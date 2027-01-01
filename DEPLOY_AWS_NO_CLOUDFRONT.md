# Deploy with your account's permissions (no CloudFront)

Your IAM policy allows EC2, SSM, IAM, ECR, S3 and Bedrock in **us-east-1 only**. It does **not** include CloudFront, load balancers, ACM, Route 53, or Lightsail. So the public HTTPS URL comes from **Caddy on the EC2 instance + a free DuckDNS subdomain** (free Let's Encrypt certificate).

```
Browser ──HTTPS──► yourapp.duckdns.org ──► Elastic IP ──► EC2 (t2.micro/t2.medium)
                                                            ├─ caddy  :80/:443  (TLS)
                                                            └─ app    :8501     (Streamlit, internal only)
```

## Limits from your policy that affect the steps
| Rule in your policy | What to do |
|---|---|
| Everything is restricted to `aws:RequestedRegion = us-east-1` | Set the console region to **N. Virginia (us-east-1)** for every step. A different region is the most likely reason `ecr:CreateRepository` was denied. |
| EC2 instance type must be one of `t2.micro, t2.medium, t2.xlarge, m4.large, m4.xlarge, g4dn.*` | **`t3.small` will be rejected.** Use **t2.micro** (1 GB, free-tier eligible on many accounts) with swap, or **t2.medium** (4 GB, about $34/month) if it runs out of memory. |
| EBS volume must be < 100 GB | 20 GiB is fine. |
| No CloudFront / ELB / ACM / Route 53 | Use Caddy + DuckDNS instead (below). |

## Do Steps 1–4 from `DEPLOY_AWS_CONSOLE.md` unchanged
Remember to be in **us-east-1**: ECR repository, push the image, SSM parameters, and the IAM role `travel-planner-ec2`. Your policy allows `ecr:*` and `iam:*` there. If ECR is still denied in us-east-1, use Docker Hub instead (see my earlier answer); something outside this policy (a permissions boundary or SCP) is overriding it.

## Step 5: Security group (different from the CloudFront version)
EC2 → Security Groups → Create: name `travel-planner`, default VPC. Inbound rules:
- **HTTP 80** from `0.0.0.0/0` (Let's Encrypt validation and the redirect to HTTPS)
- **HTTPS 443** from `0.0.0.0/0`

No port 8501 and no SSH. Streamlit stays internal.

## Step 6a: Reserve a fixed IP
EC2 → **Elastic IPs → Allocate Elastic IP address** → Allocate. Note the IP (e.g. `3.91.10.20`). It is free while attached to a running instance.

## Step 6b: Get a free domain name
1. Sign in at **duckdns.org** (GitHub/Google login).
2. Create a subdomain, e.g. `jaipur-planner` → `jaipur-planner.duckdns.org`.
3. Set its IP to your Elastic IP and click **update**.

(No signup alternative: use `3-91-10-20.sslip.io` for IP `3.91.10.20`. It works, but Let's Encrypt rate limits are shared by all sslip.io users, so issuance can fail.)

## Step 6c: Launch the instance
EC2 → Launch instances:

| Setting | Value |
|---|---|
| AMI | Amazon Linux 2023, **x86_64** |
| Instance type | **t2.micro** (or t2.medium) |
| Key pair | Proceed without |
| Public IP | Enable |
| Security group | `travel-planner` |
| Storage | 20 GiB gp3 |
| IAM instance profile | `travel-planner-ec2` |

**User data** (replace `ACCOUNT_ID` and `DOMAIN`):
```bash
#!/bin/bash
set -euo pipefail
REGION=us-east-1; ACCOUNT_ID=ACCOUNT_ID; APP=travel-planner
DOMAIN=jaipur-planner.duckdns.org
IMAGE=$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com/$APP:latest

# 2 GB swap so a 1 GB instance doesn't get OOM-killed
if [ ! -f /swapfile ]; then
  dd if=/dev/zero of=/swapfile bs=1M count=2048
  chmod 600 /swapfile; mkswap /swapfile; swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

dnf install -y docker
systemctl enable --now docker

# secrets from Parameter Store -> root-only env file
umask 077
aws ssm get-parameters-by-path --region $REGION --path /$APP --with-decryption \
  --query 'Parameters[*].[Name,Value]' --output text | \
while IFS=$'\t' read -r name value; do echo "${name##*/}=$value"; done > /root/app.env

aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin $ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com
docker pull $IMAGE

docker network create web 2>/dev/null || true
docker rm -f app caddy 2>/dev/null || true
docker run -d --name app --network web --restart unless-stopped --env-file /root/app.env $IMAGE

printf '%s {\n  reverse_proxy app:8501\n}\n' "$DOMAIN" > /root/Caddyfile
docker run -d --name caddy --network web --restart unless-stopped \
  -p 80:80 -p 443:443 \
  -v /root/Caddyfile:/etc/caddy/Caddyfile -v caddy_data:/data caddy:2
```
Launch, then **Elastic IPs → select yours → Actions → Associate Elastic IP address** → pick the new instance.

## Step 7: Test
Wait about 2–3 minutes after the IP is associated, then open `https://jaipur-planner.duckdns.org`. Caddy requests the certificate on first start and retries on its own, so the first load can take about a minute if DNS had not propagated yet.

Check from **EC2 → Connect → Session Manager**:
```bash
sudo docker ps                 # app and caddy both Up
sudo docker logs caddy | tail  # look for "certificate obtained successfully"
sudo docker logs app | tail
free -m                        # check swap and memory use
```

## Updating, costs, teardown
- **Update:** push a new image (Step 2), then in Session Manager run `sudo bash /var/lib/cloud/instance/scripts/part-001`.
- **If the app gets killed for memory:** stop the instance, **Actions → Instance settings → Change instance type → t2.medium**, start it.
- **Costs:** a t2.micro may be free-tier eligible (check Billing), a t2.medium is about $34/month, and an idle Elastic IP not attached to a running instance is billed. Set a Budget alert.
- **Teardown:** terminate the instance, **release the Elastic IP**, delete the security group, ECR repo, the four SSM parameters and the IAM role.
- **Security:** anyone with the URL spends your OpenAI/Tavily/SerpApi credits. Add a password to `app.py` and set provider spend limits. The shared `TAVILY_CAPTURE` buffer issue in `DEPLOY_AWS.md` Section 11 still applies.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `UnauthorizedOperation` on launch mentioning instance type | Type isn't in your allowed list; use t2.micro or t2.medium. |
| Any "not authorized" in another region | Switch the console to us-east-1. |
| Browser shows a certificate error | DuckDNS record doesn't point at the Elastic IP yet, or ports 80/443 aren't open. Check `sudo docker logs caddy`. |
| Caddy says too many requests | Let's Encrypt rate limit (common with sslip.io). Use DuckDNS. |
| Connection refused on `https://` | The EIP isn't associated, or the `caddy` container isn't running (`sudo docker ps`). |
