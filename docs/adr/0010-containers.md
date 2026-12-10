# ADR-0010: Run the services as Docker containers, image shipped through S3
- Status: accepted (M3)

## Context
The M2 deployment copied a tarball of Python files to each instance and ran it as a systemd service. M3 runs
7 processes on 3 nodes (2 replicas per node plus the coordinator on its own instance). The same image should run
on a laptop and in AWS, and a redeploy should replace the code without touching the data.

## Options considered
| Option | Verdict |
|---|---|
| Keep tarball + systemd | works, but one service file per replica and no isolation between the two replicas on a node |
| ECS / EKS | no: needs IAM roles, which the sandbox refuses to create |
| ECR (registry) | no: instances have no IAM role to pull, and no internet from private subnets |
| **Docker on EC2, image as a file in S3** ✔ | one image, two commands (`coordinator.py`, `replica.py`), no registry |

## Decision
- One `Dockerfile` (python:3.12-slim, the `app/` folder). The command selects the role.
- `deploy.sh app` builds it for `linux/amd64`, runs `docker save | gzip`, uploads to the artifact bucket and creates a pre-signed URL.
- Each instance installs Docker (Amazon Linux 2023 packages come from S3 through the free gateway endpoint), downloads the image, runs `docker load`, then
  `docker run -d --restart unless-stopped --network host -v /var/lib/kv/<name>:/data` for each of its containers.
- Host networking keeps ports and addresses as they were in M2. The log lives in the mounted host folder.
- The boot script runs on every boot, so a UserData change (new image URL) re-creates the containers with the new image and the same data folder.

## Consequences
- (+) Same image locally and in AWS. A redeploy never deletes the data folder.
- (+) `docker logs a1` shows one replica's output, `docker stop a3` is a clean failure test.
- (-) The image URL is a pre-signed URL that expires with the lab session. A reboot later keeps the already loaded image (tag `kv-app:current`).
- (-) Building needs Docker on the machine that runs `deploy.sh` (or use the pipeline). On Apple Silicon the image is built for x86_64, which is slower.
- (-) Docker's package install on the private nodes depends on the S3 endpoint reaching the Amazon Linux repositories. If it does not, turn on the NAT option of the network stack for the first boot.

## Revisit when
The sandbox allows IAM roles (then pull from ECR) or the project moves to an orchestrator.
