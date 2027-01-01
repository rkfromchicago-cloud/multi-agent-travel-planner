# Deploy via the AWS Console (click-by-click)

Same architecture as `DEPLOY_AWS.md`, but done in the web console:
**ECR (image) → SSM (secrets) → IAM role → Security group → EC2 → CloudFront (free HTTPS URL).**

Before you start:
- Rotate your OpenAI, Tavily and SerpApi keys (the old ones are in git history). See `DEPLOY_AWS.md` Section 0.
- Pick **one region** (e.g. `us-east-1`, N. Virginia) in the region selector at the top right. Stay in it for every step except CloudFront, which is global.
- Note your 12-digit **Account ID** (top-right menu).

---

## Step 1: Create the ECR repository (holds your Docker image)
1. Console search bar → **ECR** → **Create repository**.
2. Visibility: **Private**. Name: `travel-planner`. Leave the rest default → **Create**.
3. Open the repository → click **View push commands**. Keep that dialog open; you'll use it in Step 2.

## Step 2: Build and push the image (terminal on your Mac)
The console shows 4 commands. Run them from the project root, with one change: **add `--platform linux/amd64`** to the build, because the EC2 instance is x86_64 and your Mac may be Apple Silicon.

```bash
# 1. Login (copy from the dialog; it looks like this)
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin <ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com

# 2+3+4. Build, tag and push in one go
docker buildx build --platform linux/amd64 \
  -t <ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com/travel-planner:latest --push .
```
You need `aws configure` (or `aws sso login`) done locally for the login step. Refresh the ECR page; you should see an image tagged `latest`.

## Step 3: Store secrets in Systems Manager Parameter Store
Console → **Systems Manager** → **Parameter Store** → **Create parameter**. Create four, one at a time:

| Name | Type | Value |
|---|---|---|
| `/travel-planner/OPENAI_API_KEY` | **SecureString** | your new key |
| `/travel-planner/TAVILY_API_KEY` | **SecureString** | your new key |
| `/travel-planner/SERPAPI_API_KEY` | **SecureString** | your new key |
| `/travel-planner/OPENAI_CHAT_MODEL` | String | `gpt-4o-mini` |

Tier: Standard (free). KMS key: the default `alias/aws/ssm`.

## Step 4: Create the IAM role for the server
1. **IAM** → **Roles** → **Create role**.
2. Trusted entity: **AWS service**; use case **EC2** → Next.
3. Attach these two managed policies (search by name, tick each):
   - `AmazonSSMManagedInstanceCore` (lets you open a shell from the console, no SSH)
   - `AmazonEC2ContainerRegistryReadOnly` (lets the server pull your image)
4. Role name: `travel-planner-ec2` → **Create role**.
5. Open the new role → **Add permissions → Create inline policy** → **JSON** tab, paste (replace `REGION` and `ACCOUNT_ID`):
```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["ssm:GetParametersByPath", "ssm:GetParameters", "ssm:GetParameter"],
    "Resource": [
      "arn:aws:ssm:REGION:ACCOUNT_ID:parameter/travel-planner",
      "arn:aws:ssm:REGION:ACCOUNT_ID:parameter/travel-planner/*"
    ]
  }]
}
```
   Name it `ssm-read` → **Create policy**.

## Step 5: Create the security group
1. **EC2** → **Security Groups** → **Create security group**.
2. Name: `travel-planner`. Description: `Streamlit via CloudFront`. VPC: the default one.
3. **Inbound rules → Add rule:**
   - Type: **Custom TCP**, Port range: **8501**
   - Source: click the box, choose the **prefix list** `com.amazonaws.global.cloudfront.origin_facing`
4. **Do not add SSH (22).** You'll use Session Manager. Leave outbound as default (all).
5. **Create security group.**

## Step 6: Launch the EC2 instance
EC2 → **Instances** → **Launch instances**:

| Setting | Value |
|---|---|
| Name | `travel-planner` |
| AMI | **Amazon Linux 2023** (64-bit **x86**) |
| Instance type | **t3.small** (2 GB). t3.micro may be free-tier but is tight on memory |
| Key pair | **Proceed without a key pair** (we use Session Manager) |
| Network / Subnet | default VPC, any public subnet |
| Auto-assign public IP | **Enable** |
| Security group | **Select existing** → `travel-planner` |
| Storage | 20 GiB gp3 |

Expand **Advanced details**:
- **IAM instance profile:** `travel-planner-ec2`
- **User data:** paste this, after replacing `REGION` and `ACCOUNT_ID` (the same two values as Step 4):
```bash
#!/bin/bash
set -euo pipefail
REGION=REGION; ACCOUNT_ID=ACCOUNT_ID; APP=travel-planner
IMAGE=$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com/$APP:latest

dnf install -y docker
systemctl enable --now docker

umask 077
aws ssm get-parameters-by-path --region $REGION --path /$APP --with-decryption \
  --query 'Parameters[*].[Name,Value]' --output text | \
while IFS=$'\t' read -r name value; do echo "${name##*/}=$value"; done > /root/app.env

aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin $ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com
docker pull $IMAGE
docker rm -f app 2>/dev/null || true
docker run -d --name app --restart unless-stopped -p 8501:8501 --env-file /root/app.env $IMAGE
```
→ **Launch instance**. Wait about 2–3 minutes until **Status check: 2/2 passed**.

**Verify the app started:**
1. Select the instance → **Connect** → **Session Manager** tab → **Connect**. (If the button is greyed out, wait a couple of minutes for the SSM agent to register, and confirm the IAM profile is attached.)
2. In the shell:
```bash
sudo docker ps                # 'app' should be Up
sudo docker logs app | tail   # should show "You can now view your Streamlit app"
```
3. Copy the instance's **Public IPv4 DNS** (e.g. `ec2-3-xx-xx-xx.compute-1.amazonaws.com`) from the instance details. You need it next.

## Step 7: CloudFront gives you the free public HTTPS URL
Console → **CloudFront** → **Create distribution** (choose the **Free** plan if offered; the pay-as-you-go plan is also pennies at demo traffic. Check the current plan names in the console).

- **Origin domain:** paste the Public IPv4 DNS from Step 6. If the console tries to auto-fill an S3 bucket, make sure you picked **Custom origin** / typed the EC2 name.
- **Protocol:** **HTTP only**
- **HTTP port:** **8501**
- **Viewer protocol policy:** **Redirect HTTP to HTTPS**
- **Allowed HTTP methods:** **GET, HEAD, OPTIONS, PUT, POST, PATCH, DELETE**
- **Cache policy:** **CachingDisabled**
- **Origin request policy:** **AllViewer**
- **WAF:** you can skip it for a demo.

→ **Create distribution**. Wait for **Last modified** to change from "Deploying" to a date (about 3–5 minutes).

Your public URL is the **Distribution domain name**, `https://dxxxxxxxxxxxx.cloudfront.net`. Open it. The first page load can take about 10 seconds.

---

## Updating the app later
1. Rebuild and push (Step 2 commands).
2. EC2 → select the instance → **Connect → Session Manager** and run:
```bash
sudo bash /var/lib/cloud/instance/scripts/part-001
```
   This re-runs the user-data script, which pulls the new image and restarts the container. It also re-reads the secrets, so key changes in Parameter Store take effect the same way.

## Cost guardrails (do this now)
- **Billing → Budgets → Create budget → Cost budget**, $10/month with an email alert.
- Set a **hard monthly limit** in the OpenAI, Tavily and SerpApi dashboards. Anyone with the URL can spend your credits. Consider adding a password to `app.py` (see `DEPLOY_AWS.md` Section 11).
- To stop all charges, follow the teardown below.

## Teardown (console)
1. **CloudFront:** select the distribution → **Disable** → after it deploys, **Delete**.
2. **EC2:** Instances → select → **Instance state → Terminate**. Then delete the security group `travel-planner`.
3. **ECR:** delete the `travel-planner` repository.
4. **Parameter Store:** delete the four `/travel-planner/*` parameters.
5. **IAM:** delete the role `travel-planner-ec2`.

## Troubleshooting
| Symptom | Fix |
|---|---|
| CloudFront shows 502/504 | Security group rule uses the CloudFront prefix list on 8501; `sudo docker ps` shows `app`; the origin is **HTTP only, port 8501**. |
| Page loads then stuck on "Connecting…" | Origin request policy must be **AllViewer** and cache policy **CachingDisabled**. If it persists, see `DEPLOY_AWS.md` Section 8 (CORS/XSRF flags). |
| Session Manager button disabled | Instance profile `travel-planner-ec2` attached? Wait 2–3 min after launch. |
| `app` container not running | In the shell: `sudo cat /var/log/cloud-init-output.log \| tail -50`. Usual causes: wrong `REGION` or `ACCOUNT_ID` in the user data, no `latest` image in ECR, or the SSM policy resource path doesn't match `/travel-planner/*`. |
| Container killed or out of memory | Use t3.small or larger, or add swap (`DEPLOY_AWS.md` Section 9). |
