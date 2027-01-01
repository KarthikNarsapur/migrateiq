# Temporary self-hosted runners

> **Retired.** The servers are out of use once the variables `RUNNER_BUILD` and `RUNNER_DEPLOY` are deleted. The owner
> deleted both on 2027-01-01. Remove what is left in the order under [Remove it](#remove-it).
>
> **A repository with self-hosted runners must never be public.** Anyone could then open a pull request from a fork
> that runs their code on the server. Deleting the variables does not prevent this, because a pull request can name the
> runner's label itself. Before the repository is made public, no runner may be listed under **Settings > Actions >
> Runners**. If one was listed while the repository was public, do not use that server again: terminate it, and replace
> the Cloudflare token if it was the build server.

For the days when the GitHub Actions minutes are used up. Normally all jobs run on GitHub's machines, and they do so
again as soon as the two repository variables below are deleted.

| Server | Variable | Label | Runs |
|---|---|---|---|
| Build | `RUNNER_BUILD` | `migrateiq-build` | All checks, the build, and publishing to Cloudflare Pages |
| Deploy | `RUNNER_DEPLOY` | `migrateiq-deploy` | Only the `deploy` job, which gets AWS access and installs no packages |

**Never give one server both labels.** Code from a package that ran on the build server could otherwise take the AWS
access of the deploy job. `terraform-plan` always runs on GitHub's machines, so a pull request that changes `infra/`
has to wait until there are minutes again.

## What is less safe than GitHub's machines

- GitHub's machines are new for every job. These are cleaned, but that is hygiene and not a security boundary: a
  malicious npm or pip package on the build server could stay there. It could then change the Lambda package or the
  site before they are hashed, or take the Cloudflare token. It could not reach the AWS access of the deploy server.
- Labels are not access control. A pull request that changes a workflow can choose the deploy server. Review every
  change under `.github/` before it is pushed, and keep the repository private.
- After any suspicion, terminate the build server, replace the Cloudflare token, and create a new server.
- Remove both servers as soon as there are minutes again.

## Create a server (do this once for each)

1. In the EC2 console, Region Mumbai (`ap-south-1`), choose **Launch instance**:
   - Name: `migrateiq-build` or `migrateiq-deploy`
   - Image: **Ubuntu Server 24.04 LTS**, 64-bit (x86)
   - Instance type: `c8i.large` for the build server (or `c7i.large` if it is not offered), `t3a.medium` for the deploy
     server. On a `t3a.medium` the tests that measure speed fail, because it is about 3 times slower than GitHub's.
   - Key pair: **Proceed without a key pair**
   - Network settings, **Edit**: public IP on; one inbound rule, type SSH, source type **Custom**, source the prefix
     list `com.amazonaws.ap-south-1.ec2-instance-connect`. No other inbound rule.
   - Storage: 30 GiB gp3, **Encrypted**
   - Advanced details: IAM instance profile **none**; Shutdown behavior **Stop**; Metadata version **V2 only**;
     Credit specification **Unlimited** (the default; only the deploy server has it);
     User data: the whole content of `scripts/runner_user_data.sh`
2. Wait about 5 minutes. Select the server, choose **Connect**, then **EC2 Instance Connect**, then **Connect**.
3. Check that the setup has finished. This must print `/opt/migrateiq/ready`:

   ```bash
   ls /opt/migrateiq/ready
   ```

4. Become the runner user and open its folder:

   ```bash
   sudo -iu runner
   ```

   ```bash
   cd ~/actions-runner
   ```

5. On GitHub, open the repository, **Settings > Actions > Runners > New self-hosted runner**, and choose **Linux** and
   **x64**. Run the commands under **Download**, except the first line that makes and opens a folder. Include the one that
   checks the hash.
6. Run the `./config.sh` command under **Configure**, with this added at its end (for the other server:
   `migrateiq-deploy`):

   ```text
   --unattended --name migrateiq-build --labels migrateiq-build
   ```

   The token in that command is valid for one hour. Do not send it to anyone. Do not run `./run.sh`.
7. Turn on the cleaning before and after every job, then leave the runner user:

   ```bash
   printf 'ACTIONS_RUNNER_HOOK_JOB_STARTED=/opt/migrateiq/clean.sh\nACTIONS_RUNNER_HOOK_JOB_COMPLETED=/opt/migrateiq/clean.sh\n' >> .env
   ```

   ```bash
   exit
   ```

8. Start the runner as a service, also after a restart:

   ```bash
   sudo bash -c 'cd /home/runner/actions-runner && ./svc.sh install runner && ./svc.sh start'
   ```

9. GitHub now shows the runner as **Idle**. In EC2, remove the inbound SSH rule from the server's security group.
10. On GitHub, **Settings > Secrets and variables > Actions > Variables**, create the variable from the table, with the
    label as its value. Create `RUNNER_DEPLOY` only when the deploy server exists.

## Use it

A server stops by itself after 60 minutes without a job. Start it in the EC2 console before there is work: the build
server for checks, both for a deployment. A job waits up to 24 hours for its server.

## Cost

In Mumbai a `c8i.large` costs 0.0937 USD and a `t3a.medium` 0.0246 USD per hour while it runs, plus 0.005 USD per hour
for its public address. The disk costs about 0.09 USD per day, also while the server is stopped. Long stretches of heavy work on the `t3a.medium` can add about
0.05 USD per vCPU and hour, which AWS charges for CPU above the basic level.

## Remove it

Keep this order, so that no job waits for a server that is gone and nothing that costs money is left.

1. **Variables.** On GitHub, **Settings > Secrets and variables > Actions > Variables**, delete `RUNNER_BUILD` and
   `RUNNER_DEPLOY`. New jobs use GitHub's machines again. Wait until no job is running on the servers.
2. **Runners.** On GitHub, **Settings > Actions > Runners**, remove both. The list must be empty.
3. **Servers.** In EC2, **terminate** both servers. Stopping them is not enough.
4. **Volumes.** In EC2 under **Volumes**, check that their disks are gone, and delete any that are left.
5. **Security groups.** In EC2, delete the security groups of both servers. This works only after the servers are
   terminated.
