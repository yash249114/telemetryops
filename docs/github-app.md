# Create the GitHub App

You do this once, in your own GitHub account. On a [server](hosting.md), skip steps 1 and 5 and use `https://<your domain>/webhooks/github` as the webhook URL.

1. Open <https://smee.io/new> and copy the URL. It forwards GitHub's webhooks to your computer. Anyone who has the URL can read them, so use it for development only.
2. Open <https://github.com/settings/apps/new> and fill in:
   - **GitHub App name**: any free name, for example `telemetryops-<your login>`
   - **Homepage URL**: your repository's URL
   - **Webhook URL**: the smee URL
   - **Webhook secret**: a long random value. Save it for step 4.
   - **Repository permissions**: Contents, Pull requests and Issues: read and write. Checks, Actions and Metadata: read-only. Add Workflows: read and write only if agents may change files in `.github/workflows/`, which always needs your approval first.
   - **Subscribe to events**: Push, Pull request, Issues, Issue comment, Workflow run
   - **Where can this app be installed**: Only on this account
3. On the app's page, note the **App ID**. Then choose **Generate a private key** and keep the `.pem` file outside this folder.
4. In `.env`, set `GITHUB_APP_ID`, `GITHUB_WEBHOOK_SECRET`, `GITHUB_PRIVATE_KEY_PATH` (full path, with forward slashes) and `ADMIN_API_KEY` (another long random value). Put your GitHub login in `GITHUB_ALLOWED_USERS` to start tasks from comments.
5. Restart the services with `docker compose up -d`, then start the forwarder and leave it running:
   ```
   npx smee-client --url <smee URL> --target http://127.0.0.1:8000/webhooks/github
   ```
6. On the app's page, choose **Install App** and pick only the repositories you want.
7. Check that they appear:
   ```
   curl -H "Authorization: Bearer <ADMIN_API_KEY>" http://127.0.0.1:8000/v1/projects
   ```

If the webhook answers 503, a GitHub setting is missing or the key path is wrong.

If a delivery failed, open the app's **Advanced** page and choose **Redeliver**.
