# Create the Slack app

Optional. It brings incident alerts, the `/telemetryops` command, and approve and cancel buttons.

Slack needs a public HTTPS address for the API. On a [server](hosting.md), that is your domain. For development, use a tunnel such as `cloudflared tunnel --url http://127.0.0.1:8000`.

1. Open <https://api.slack.com/apps>, choose **Create New App**, then **From a manifest**, pick your workspace and paste this with your address:
   ```yaml
   display_information:
     name: TelemetryOps
   features:
     bot_user:
       display_name: TelemetryOps
     slash_commands:
       - command: /telemetryops
         url: https://YOUR-ADDRESS/webhooks/slack/command
         description: Start a task on a repository
         usage_hint: <repo> <task>
   oauth_config:
     scopes:
       bot: [chat:write, commands]
   settings:
     interactivity:
       is_enabled: true
       request_url: https://YOUR-ADDRESS/webhooks/slack/action
   ```
2. Choose **Install to Workspace**, then invite the bot to your alert channel with `/invite @TelemetryOps`.
3. In `.env`, set:
   - `SLACK_BOT_TOKEN`: **OAuth & Permissions**, Bot User OAuth Token
   - `SLACK_SIGNING_SECRET`: **Basic Information**, Signing Secret
   - `SLACK_CHANNEL`: the channel's id, at the bottom of its details
   - `SLACK_ALLOWED_USERS`: your member id, from your profile's menu
4. Run `docker compose up -d`.
