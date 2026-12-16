# Google Calendar OAuth 2.0 Setup Guide (2 Minutes)

Course Planner AI Agent connects directly to your Google Calendar so it can inspect existing busy events, schedule all course deadlines and proactive study milestones, and configure **automatic Google Calendar email reminders** sent straight to your Gmail inbox.

> **Note:** Even before completing these steps, the app runs out of the box in **Local Sandbox Mode** so you can test everything immediately. Complete this guide whenever you're ready to sync with your real Google Calendar.

---

## Step-by-Step Instructions

1. **Open Google Cloud Console**
   - Go to [https://console.cloud.google.com/](https://console.cloud.google.com/) and sign in with your Google account.
   - Click the project dropdown (top-left) → **New Project** (e.g. `Course-Planner-AI`) → **Create**.

2. **Enable the Google Calendar API**
   - Open **APIs & Services → Library** in the left menu.
   - Search for **Google Calendar API**, click it, and click **Enable**.

3. **Configure the OAuth Consent Screen**
   - Go to **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Overview**).
   - Select **External** (or **Internal** if using a Google Workspace org).
   - Fill in App Name (`Course Planner AI Agent`), User Support Email (your Gmail), and Developer Contact Email (your Gmail).
   - Under **Audience / Test Users**, click **+ Add Users** and add your Gmail address (and any teammate/professor Gmail accounts you want to test with!).

4. **Create OAuth 2.0 Client Credentials**
   - Go to **APIs & Services → Credentials** (or **Google Auth Platform → Clients**).
   - Click **+ Create Credentials → OAuth client ID**.
   - Application type: **Web application** *(recommended for the Web UI)*.
     - Name: `Course Planner Local Web`
     - Under **Authorized redirect URIs**, click **+ Add URI** and add:
       ```
       http://127.0.0.1:8000/auth/google/callback
       http://localhost:8000/auth/google/callback
       ```
   - Click **Create**, then click **Download JSON**.

5. **Add `credentials.json` to the App**
   - Either:
     - Click **OAuth Setup** in the top bar of the Web UI and upload the downloaded JSON file, **OR**
     - Rename the downloaded file to `credentials.json` and place it directly inside the project root folder (`LLM_Project_Second/credentials.json`).

6. **Sign In & Verify**
   - Click **Connect Google Calendar** in the Web UI.
   - Sign in with the Google account you added as a Test User.
   - If Google shows *"Google hasn't verified this app"* (normal for personal test apps), click **Advanced → Go to Course Planner AI Agent (unsafe) → Continue** and approve Calendar access.
   - The top bar badge will turn green: `Google: your.email@gmail.com`.

---

## How Automatic Email Reminders Work

- Every event created by the agent sets explicit Google Calendar reminder overrides:
  ```json
  "reminders": {
    "useDefault": false,
    "overrides": [
      {"method": "email", "minutes": 1440},
      {"method": "email", "minutes": 60},
      {"method": "popup", "minutes": 30}
    ]
  }
  ```
- Google Calendar automatically emails the connected Google account before each event with the full event title, time, and the agent's custom description (telling you which deadline is due today or which chapters you should have studied by now).
- **1-Minute Live Test Tip:** In 1-Minute Test Mode, the agent anchors `T+0:00` to **~2 minutes from now** (spanning 60 seconds total) with `email` reminders at `1 minute before` so the reminder trigger time is cleanly in the future and fires live!
