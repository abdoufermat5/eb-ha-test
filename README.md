# AWS Elastic Beanstalk — Blue/Green Deployment Lab

A small demo project to explore **AWS Elastic Beanstalk**: deploying a Flask application, single-instance configuration that fits the free tier, and testing the **Blue/Green** pattern with `eb swap` (cutover and fast rollback).

> **Why single instance?** The AWS free tier offers 750 hours/month of t3.micro. With two environments running in real HA (multi-AZ, ALB), you blow through that quota quickly. This lab prioritizes **strict zero cost** at the price of true HA — the goal is to learn the workflow, not to run production.

---

## 📋 Table of Contents

- [Architecture](#architecture)
- [Prerequisites](#prerequisites)
- [Project Structure](#project-structure)
- [Setup](#setup)
- [Initial Deployment](#initial-deployment)
- [Testing Deployment Modes](#testing-deployment-modes)
- [Cleanup](#cleanup)
- [Key Concepts](#key-concepts)
- [Lab Limitations](#lab-limitations)

---

## Architecture

```
                        ┌──────────────────────────────┐
                        │      AWS Beanstalk            │
                        │                                │
   user ──HTTP──▶  CNAME eb-blue.eu-west-3...           │
                        │       │                        │
                        │       ▼                        │
                        │  ┌─────────────┐               │
                        │  │ EC2 t3.micro│ ← Flask app   │
                        │  │   (Blue)    │   /health     │
                        │  └─────────────┘   /version    │
                        │                                │
                        │  ┌─────────────┐               │
                        │  │ EC2 t3.micro│ ← Flask app   │
                        │  │   (Green)   │   (clone)     │
                        │  └─────────────┘               │
                        │       ▲                        │
                        │       │                        │
                user ──▶ CNAME eb-green.eu-west-3...    │
                        └──────────────────────────────┘

                  swap → exchanges CNAMEs between Blue and Green
```

Each Beanstalk environment in `--single` mode provisions:
- 1 EC2 t3.micro instance with Elastic IP
- 1 security group
- A CNAME `<env-name>.<region>.elasticbeanstalk.com`
- A CloudFormation stack managed by Beanstalk
- Log streaming to CloudWatch

No ALB, no Auto Scaling Group, no NAT Gateway → near-zero cost.

---

## Prerequisites

- **AWS account** with programmatic access (Access Key / Secret Key)
- **AWS CLI** v2 installed and configured
- **EB CLI** v3.20+ (installable via `pipx`, `uv tool`, or `brew`)
- **Python 3.11+** for local development
- **AWS Budget** configured in "Zero spend" mode (strongly recommended)

### Install the EB CLI with `uv`

```bash
# If uv isn't installed yet
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install eb
uv tool install awsebcli
eb --version
```

### Configure a dedicated AWS profile

```bash
aws configure --profile perso
# Access Key, Secret Key, region eu-west-3, output json
```

> ⚠️ **Multi-account setup**: if you also use AWS for work, create a separate named profile so you never confuse them. This lab uses `--profile perso` everywhere.

---

## Project Structure

```
.
├── application.py              # Flask application
├── requirements.txt            # Python dependencies
├── .ebignore                   # Files excluded from EB bundle
├── .ebextensions/
│   └── 01-config.config        # Environment configuration
└── README.md
```

### `application.py`

A small Flask app with three endpoints:
- `/` — JSON info (version, hostname, uptime)
- `/health` — endpoint used by Beanstalk for health checks
- `/version` — returns the current version only

The version is read from the `APP_VERSION` environment variable, which lets us simulate deployments without modifying the code.

### `.ebextensions/01-config.config`

Configuration injected by Beanstalk into the CloudFormation stack:
- Instance type `t3.micro`
- Application health check on `/health`
- Health system in `basic` mode (avoids paid CloudWatch metrics)
- Logs streamed to CloudWatch with 1-day retention
- `APP_VERSION` environment variable

---

## Setup

### 1. Clone the repo

```bash
git clone <this-repo>
cd <this-repo>
```

### 2. Test locally (optional)

```bash
uv venv
source .venv/bin/activate
uv pip install -r requirements.txt
python application.py
# → http://localhost:8000
```

### 3. Configure an AWS Budget (do this BEFORE creating anything)

AWS Console → **Billing and Cost Management** → **Budgets** → **Create budget** → "Zero spend budget" template → email alert.

This warns you the moment a single cent gets billed. Essential safety net.

### 4. Initialize Beanstalk

```bash
eb init eb-test-app \
  --profile perso \
  --region eu-west-3 \
  --platform "Python 3.11"
```

This creates `.elasticbeanstalk/config.yml` which locks the AWS profile for this project. All subsequent `eb` commands automatically target the right account.

Verify:

```bash
aws sts get-caller-identity --profile perso
# Account: <your Account ID>
```

---

## Initial Deployment

### Create the Blue environment

```bash
eb create eb-blue \
  --single \
  --instance-types t3.micro \
  --envvars APP_VERSION=v1.0.0
```

The `--single` flag is critical: it tells Beanstalk to create **only one EC2 instance**, with no ALB or ASG. Creation takes ~3-5 minutes.

### Verify

```bash
eb status                                    # Ready status + Health Green
eb open                                      # opens in browser
curl http://$(eb status | awk '/CNAME/ {print $2}')/
```

Expected response:

```json
{
  "message": "Hello from Beanstalk",
  "version": "v1.0.0",
  "hostname": "ip-172-31-x-x",
  "uptime_seconds": 42
}
```

---

## Testing Deployment Modes

### Watch script

In a separate terminal, run this watch to visualize changes in real time:

```bash
URL=$(eb status | awk '/CNAME/ {print $2}')
while true; do
  printf "%s → " "$(date +%H:%M:%S)"
  curl -s -m 2 "http://$URL/" \
    | python3 -c "import sys,json; d=json.load(sys.stdin); print(f\"v={d['version']} host={d['hostname'][:15]} up={d['uptime_seconds']}s\")" \
    2>/dev/null || echo "TIMEOUT"
  sleep 1
done
```

### Test 1 — In-place deployment

On the Blue environment, update the env variable:

```bash
eb setenv APP_VERSION=v2.0.0
```

**Expected observations**:
- 2-3 seconds of timeout while the service restarts
- Hostname unchanged (same EC2)
- Uptime resets to 0
- Version flips to v2.0.0

> In single instance, **all policies (Rolling, Immutable, etc.) behave like a simple restart**. To distinguish modes, you'd need ≥ 2 instances in an ASG.

### Test 2 — Blue/Green with `eb swap`

This is the interesting pattern to test in single instance.

#### a. Clone Blue into Green

```bash
eb clone eb-blue --clone_name eb-green --exact
```

⚠️ During this step, **2 instances are running**. Limit the total Blue/Green test duration to 30-60 minutes to stay within quotas.

#### b. Deploy a new version on Green only

```bash
eb setenv APP_VERSION=v3.0.0 -e eb-green
```

Meanwhile, the watch on Blue continues serving v2.0.0 with no interruption.

Verify:

```bash
# Blue still on v2
curl http://$(eb status eb-blue | awk '/CNAME/ {print $2}')/version

# Green on v3
curl http://$(eb status eb-green | awk '/CNAME/ {print $2}')/version
```

#### c. Cutover

```bash
eb swap eb-blue --destination_name eb-green
```

Beanstalk swaps the CNAMEs. On the Blue watch you'll see:
- 2-5 seconds of TIMEOUT (DNS propagation)
- Hostname **changes** (different EC2)
- Version jumps from v2 to v3

#### d. Rollback

The same command reversed (it's symmetric):

```bash
eb swap eb-blue --destination_name eb-green
```

Back to v2 in ~30 seconds, **without rebuilding**.

---

## Cleanup

> ⚠️ **Must be done at the end of every session**, otherwise EC2 instances are billed 24/7.

### Terminate environments

```bash
eb terminate eb-green --force
eb terminate eb-blue --force
```

Each terminate takes 3-5 min. Run them in parallel in two terminals.

### Verify nothing is left behind

```bash
# EC2 instances
aws ec2 describe-instances \
  --profile perso --region eu-west-3 \
  --filters "Name=instance-state-name,Values=running,pending,stopping,stopped" \
  --query 'Reservations[].Instances[].[InstanceId,State.Name]' \
  --output table

# Orphan volumes
aws ec2 describe-volumes \
  --profile perso --region eu-west-3 \
  --filters "Name=status,Values=available" \
  --query 'Volumes[].[VolumeId,Size]' \
  --output table

# Unattached Elastic IPs (1ct/h)
aws ec2 describe-addresses \
  --profile perso --region eu-west-3 \
  --query 'Addresses[?AssociationId==`null`].[PublicIp]' \
  --output table

# Beanstalk CloudFormation stacks
aws cloudformation list-stacks \
  --profile perso --region eu-west-3 \
  --stack-status-filter CREATE_COMPLETE UPDATE_COMPLETE \
  --query 'StackSummaries[?starts_with(StackName, `awseb-`)].[StackName]' \
  --output table
```

If everything is empty → zero cost guaranteed.

### Delete the application (optional)

```bash
aws elasticbeanstalk delete-application \
  --profile perso --region eu-west-3 \
  --application-name eb-test-app
```

---

## Key Concepts

### Beanstalk = wrapper around CloudFormation

Under the hood, every Beanstalk environment is a **CloudFormation stack** generated automatically. You can:
- Open the CloudFormation console to see the template, resources, and events
- Extend the stack via `.ebextensions/*.config` files (CloudFormation syntax)
- Debug deployment errors via CFN events (often more informative than Beanstalk logs)

### `eb swap`: why it's fast

`eb swap` doesn't touch the EC2 instances. It **only swaps the CNAMEs** between the two environments. Consequences:
- ✅ Cutover in seconds (limited only by DNS propagation)
- ✅ Symmetric rollback: the same command reversed undoes the swap
- ⚠️ Client DNS caches can delay the switch by a few minutes — set a low TTL upstream if you put Route 53 in front

### Difference vs. real HA Blue/Green

In production, the recommended pattern would be:
- 2 **load-balanced** environments (`--elb-type application`)
- Min 2-3 instances per environment, multi-AZ
- **External** database (Multi-AZ RDS, shared or replicated)
- Externalized sessions (ElastiCache Redis)
- `Immutable` or `TrafficSplitting` deployment policy

This lab simulates the workflow without HA. The code and command sequence stay identical in HA — only the flags on `eb create` change.

---

## Lab Limitations

| Aspect | Limitation |
|---|---|
| High Availability | ❌ Single instance, no fault tolerance |
| Rolling / Immutable tests | ❌ Indistinguishable in single instance |
| Load | ❌ t3.micro, not benchmark-grade |
| Persistence | ❌ No DB; data doesn't survive a redeploy |
| Security | ⚠️ Default VPC, public EC2, unencrypted HTTP |

For a production project, you'd need at minimum:
- Private VPC with NAT
- ALB + ACM (HTTPS)
- External Multi-AZ RDS
- Secrets in Secrets Manager (not as plaintext env vars)
- CloudWatch alarms + SNS
- `Immutable` deployment policy

---

## Resources

- [Official Elastic Beanstalk documentation](https://docs.aws.amazon.com/elasticbeanstalk/)
- [EB CLI Reference](https://docs.aws.amazon.com/elasticbeanstalk/latest/dg/eb-cli3.html)
- [`.ebextensions` configuration](https://docs.aws.amazon.com/elasticbeanstalk/latest/dg/ebextensions.html)
- [Deployment policies](https://docs.aws.amazon.com/elasticbeanstalk/latest/dg/using-features.deploy-existing-version.html)

---

## License

MIT — free to use for learning and experimentation.
