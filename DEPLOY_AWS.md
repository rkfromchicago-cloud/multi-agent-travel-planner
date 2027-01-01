# Deploying the Travel Planner (Python + Streamlit) on AWS

Goal: a public HTTPS URL, lowest cost, using your existing AWS account.

## 0. Decisions and honest caveats

### "Free public domain": what AWS does and doesn't give you
- **AWS does not give free custom domains.** Route 53 domains cost about $12+/year.
- **Free option A (all-AWS, recommended): a CloudFront URL**, `https://dxxxxxxxx.cloudfront.net`. It comes with free HTTPS and supports WebSockets, which Streamlit needs.
- **Free option B: a free subdomain** (e.g. `yourapp.duckdns.org` from DuckDNS) with Caddy on the instance getting a free Let's Encrypt cert. Section 10 covers it.
- Don't expect AWS-issued certificates (ACM) on a raw `ec2-*.amazonaws.com` name. That only works on a domain you own.

### Which AWS service
| Option | Verdict |
|---|---|
| **EC2 + Docker (+ CloudFront)** | **Recommended.** Cheap, simple, WebSockets work. |
| App Runner | Avoid. No WebSocket support, so Streamlit breaks. |
| ECS Fargate + ALB | Works, but the ALB alone is about $16–20/month. It makes sense for production, not a demo. |
| Elastic Beanstalk | Works, but gives you more to manage for no gain here. |

### Cost (verify on the AWS pricing pages and your Billing console; free-tier rules have changed recently)
- **t3.small** (2 GB RAM) is about $15/month on-demand. Use it unless you're sure the free plan covers a smaller one.
- **t3.micro** (1 GB) is free-tier eligible on many accounts, but this app (langchain + langgraph + deepagents + streamlit) is tight in 1 GB. Add swap (Section 9) if you use it.
- Treat CloudFront, ECR (500 MB free for 12 months) and SSM standard parameters as effectively free at demo traffic.
- **The real cost is API usage** (OpenAI, Tavily, SerpApi). A public URL lets anyone spend your credits. See Section 11.

### Fix these in the repo first
1. **`.env` is tracked in git and holds real keys.** Rotate the OpenAI, Tavily and SerpApi keys now. Then run `git rm --cached .env` and add `.env` and `.venv/` to a new `.gitignore`. Even after removal, the keys stay in history, so treat them as leaked.
2. `.dockerignore` (added) keeps `.env` out of the image. Never bake keys into the image.
3. Pin versions: run `pip freeze > requirements.lock` locally and use that in the Dockerfile for reproducible builds. `>=` ranges can break on the server.

---

## 1. Architecture

```
Browser ──HTTPS──► CloudFront (free *.cloudfront.net, TLS, WebSocket)
                        │  HTTP :8501 (only CloudFront IPs allowed)
                        ▼
                 EC2 t3.small (Amazon Linux 2023)
                   └─ Docker container: streamlit run app.py
                        ▲ env vars from SSM Parameter Store (SecureString)
                 ECR holds the image
                 You log in via SSM Session Manager (no SSH port open)
```

## 2. Prerequisites (on your Mac)
```bash
aws configure            # or: aws sso login
aws sts get-caller-identity
docker --version
export AWS_REGION=us-east-1                 # pick one region, use it everywhere
export ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export APP=travel-planner
```

## 3. Build and push the image to ECR
```bash
aws ecr create-repository --repository-name $APP --region $AWS_REGION

aws ecr get-login-password --region $AWS_REGION | \
  docker login --username AWS --password-stdin $ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com

# --platform matters: your Mac may be Apple Silicon, the instance is x86_64
docker buildx build --platform linux/amd64 \
  -t $ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/$APP:latest --push .
```
Optional local test first:
```bash
docker run --rm -p 8501:8501 --env-file .env $APP:latest   # build without --push/platform for this
```

## 4. Store secrets in SSM Parameter Store
Use the **new, rotated** keys:
```bash
for kv in OPENAI_API_KEY=sk-... TAVILY_API_KEY=tvly-... SERPAPI_API_KEY=... ; do
  aws ssm put-parameter --region $AWS_REGION --type SecureString --overwrite \
    --name "/$APP/${kv%%=*}" --value "${kv#*=}"
done
aws ssm put-parameter --region $AWS_REGION --type String --overwrite \
  --name "/$APP/OPENAI_CHAT_MODEL" --value "gpt-4o-mini"
```

## 5. IAM role for the instance
```bash
cat > trust.json <<'EOF'
{"Version":"2012-10-17","Statement":[{"Effect":"Allow",
 "Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}
EOF
aws iam create-role --role-name $APP-ec2 --assume-role-policy-document file://trust.json
aws iam attach-role-policy --role-name $APP-ec2 --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore        # Session Manager
aws iam attach-role-policy --role-name $APP-ec2 --policy-arn arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly   # pull image

cat > ssm-read.json <<EOF
{"Version":"2012-10-17","Statement":[{"Effect":"Allow",
 "Action":["ssm:GetParametersByPath","ssm:GetParameters","ssm:GetParameter"],
 "Resource":["arn:aws:ssm:$AWS_REGION:$ACCOUNT_ID:parameter/$APP","arn:aws:ssm:$AWS_REGION:$ACCOUNT_ID:parameter/$APP/*"]}]}
EOF
aws iam put-role-policy --role-name $APP-ec2 --policy-name ssm-read --policy-document file://ssm-read.json

aws iam create-instance-profile --instance-profile-name $APP-ec2
aws iam add-role-to-instance-profile --instance-profile-name $APP-ec2 --role-name $APP-ec2
```
`SecureString` uses the default AWS-managed key, so no extra KMS permission is needed.

## 6. Network: security group
```bash
VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
SG=$(aws ec2 create-security-group --group-name $APP --description "$APP" --vpc-id $VPC --query GroupId --output text)

# Allow ONLY CloudFront to reach the app port. No SSH port at all.
PL=$(aws ec2 describe-managed-prefix-lists \
  --filters Name=prefix-list-name,Values=com.amazonaws.global.cloudfront.origin_facing \
  --query 'PrefixLists[0].PrefixListId' --output text)
aws ec2 authorize-security-group-ingress --group-id $SG --protocol tcp --port 8501 \
  --ip-permissions "IpProtocol=tcp,FromPort=8501,ToPort=8501,PrefixListIds=[{PrefixListId=$PL}]"
```
If you use Section 10 (Caddy) instead of CloudFront, open 80 and 443 to `0.0.0.0/0` rather than 8501.

## 7. Launch the EC2 instance
Save as `user-data.sh`. On first boot it installs Docker, pulls the image, reads the secrets and starts the app. The same script re-pulls on restart or redeploy.

```bash
#!/bin/bash
set -euo pipefail
REGION=us-east-1; ACCOUNT_ID=<your-account-id>; APP=travel-planner
IMAGE=$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com/$APP:latest

dnf install -y docker
systemctl enable --now docker

# secrets -> env file (root-only)
umask 077
aws ssm get-parameters-by-path --region $REGION --path /$APP --with-decryption \
  --query 'Parameters[*].[Name,Value]' --output text | \
while IFS=$'\t' read -r name value; do echo "${name##*/}=$value"; done > /root/app.env

aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin $ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com
docker pull $IMAGE
docker rm -f app 2>/dev/null || true
docker run -d --name app --restart unless-stopped -p 8501:8501 --env-file /root/app.env $IMAGE
```
Launch it:
```bash
AMI=$(aws ssm get-parameter --region $AWS_REGION \
  --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
  --query Parameter.Value --output text)

aws ec2 run-instances --region $AWS_REGION --image-id $AMI --instance-type t3.small \
  --iam-instance-profile Name=$APP-ec2 --security-group-ids $SG \
  --associate-public-ip-address --user-data file://user-data.sh \
  --block-device-mappings 'DeviceName=/dev/xvda,Ebs={VolumeSize=20,VolumeType=gp3}' \
  --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$APP}]" \
  --query 'Instances[0].InstanceId' --output text
```
Wait about 2 minutes, then get the public DNS name:
```bash
aws ec2 describe-instances --filters Name=tag:Name,Values=$APP Name=instance-state-name,Values=running \
  --query 'Reservations[0].Instances[0].PublicDnsName' --output text
```
(The public DNS changes if you stop and start the instance. Attach an Elastic IP if that bothers you. It's free while attached to a running instance.)

## 8. CloudFront: free HTTPS URL (console)
CloudFront → **Create distribution**:
- **Origin domain:** the EC2 public DNS name from Section 7.
- **Protocol:** HTTP only. **HTTP port:** 8501.
- **Viewer protocol policy:** Redirect HTTP to HTTPS.
- **Allowed HTTP methods:** GET, HEAD, OPTIONS, PUT, POST, PATCH, DELETE.
- **Cache policy:** `CachingDisabled` (`4135ea2d-6df8-44a3-9df3-4b5a84be39ad`).
- **Origin request policy:** `AllViewer` (`216adef6-5c7f-47e4-b989-5492eafa07d3`). This forwards the Host and WebSocket headers.
- **WAF:** skip for a demo (or enable basic protections if you want).

Deployment takes 3–5 minutes. Your URL is `https://<id>.cloudfront.net`.

Streamlit uses WebSockets (`/_stcore/stream`), which CloudFront supports with the settings above. If the page loads but never connects, add `--server.enableCORS=false --server.enableXsrfProtection=false` to the Dockerfile's `CMD`, rebuild and redeploy. Only do this if you need it.

CloudFront's default idle timeout is 30 s. Streamlit sends keep-alive pings, so long agent runs are normally fine. If requests are cut off, raise the origin response timeout in the origin settings (up to 60 s by default without a quota increase).

## 9. Operate it
```bash
# shell on the box (no SSH key needed)
aws ssm start-session --target <instance-id>
sudo docker logs -f app

# deploy a new version
docker buildx build --platform linux/amd64 -t $ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com/$APP:latest --push .
aws ssm send-command --instance-ids <instance-id> --document-name AWS-RunShellScript \
  --parameters 'commands=["bash /var/lib/cloud/instance/scripts/part-001"]'
#   (re-runs the user-data script: re-pulls the image and restarts the container)
```
If you change a key, update it in SSM and rerun the same script.

**Swap for 1 GB instances** (run once on the box):
```bash
sudo dd if=/dev/zero of=/swapfile bs=1M count=2048 && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile && echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

## 10. Alternative: free subdomain + Let's Encrypt (no CloudFront)
1. Create a subdomain at DuckDNS (free) and point it at the instance's Elastic IP.
2. Open ports 80 and 443 in the security group (Section 6).
3. Run Caddy in front of the app:
```bash
sudo docker network create web
sudo docker rm -f app && sudo docker run -d --name app --network web --restart unless-stopped --env-file /root/app.env $IMAGE
printf 'yourapp.duckdns.org {\n  reverse_proxy app:8501\n}\n' | sudo tee /root/Caddyfile
sudo docker run -d --name caddy --network web --restart unless-stopped -p 80:80 -p 443:443 \
  -v /root/Caddyfile:/etc/caddy/Caddyfile -v caddy_data:/data caddy:2
```
Caddy gets and renews the certificate automatically and proxies WebSockets with no extra config.

## 11. Things to fix before sharing the URL widely
1. **Your keys pay for every visitor.** Add a password gate (e.g. check `st.secrets` or an env password at the top of `app.py`) and set hard monthly spend limits in the OpenAI, Tavily and SerpApi dashboards.
2. **Shared global state in `app.py` (about line 104).** It clears and reads the module-level `TAVILY_CAPTURE` buffer, which is shared by all users in the process. With concurrent users, one person's photos and sources can show up in another's dashboard. Fine for a solo demo. For multi-user use, make the capture per-session.
3. **`InMemorySaver` loses chat memory on every restart** and doesn't scale beyond one process. For persistence use `langgraph-checkpoint-postgres` or DynamoDB.
4. **No pinned dependencies**, see Section 0.
5. Set an **AWS Budget alert** (Billing → Budgets, e.g. $10) before leaving the instance running.

## 12. Teardown
```bash
aws ec2 terminate-instances --instance-ids <instance-id>
# CloudFront: Disable the distribution, wait, then Delete it (console)
aws ecr delete-repository --repository-name $APP --force
aws ssm delete-parameters --names /$APP/OPENAI_API_KEY /$APP/TAVILY_API_KEY /$APP/SERPAPI_API_KEY /$APP/OPENAI_CHAT_MODEL
aws ec2 delete-security-group --group-id $SG        # after the instance has terminated
aws iam remove-role-from-instance-profile --instance-profile-name $APP-ec2 --role-name $APP-ec2
aws iam delete-instance-profile --instance-profile-name $APP-ec2
aws iam delete-role-policy --role-name $APP-ec2 --policy-name ssm-read
aws iam detach-role-policy --role-name $APP-ec2 --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
aws iam detach-role-policy --role-name $APP-ec2 --policy-arn arn:aws:iam::aws:policy/AmazonEC2ContainerRegistryReadOnly
aws iam delete-role --role-name $APP-ec2
```

## 13. Troubleshooting
| Symptom | Check |
|---|---|
| CloudFront 502/504 | Instance security group allows the CloudFront prefix list on 8501; `docker ps` shows `app` running; origin port is 8501 and protocol HTTP only. |
| Page loads, then "Connecting…" forever | Origin request policy must be `AllViewer`; cache policy `CachingDisabled`; try the CORS/XSRF flags in Section 8. |
| Container exits at start | `sudo docker logs app`. Usually a missing key in `/root/app.env`, or an SSM or IAM permission error in `/var/log/cloud-init-output.log`. |
| `OutOfMemory` / container killed | Use t3.small, or add swap. |
| `ModuleNotFoundError: serpapi.GoogleSearch` | Wrong package. `requirements.txt` must contain `google-search-results`, not `serpapi`. |
| ECR pull denied | Instance profile has `AmazonEC2ContainerRegistryReadOnly`; image tag and region match. |
