cd ~/webapps/version15/frappe-bench/apps/litwatch
pbpaste > litwatch/api/dashboard.py
python -m py_compile litwatch/api/dashboard.py && echo OK
git add litwatch/api/dashboard.py
git commit -m "Add Command Hub dashboard API (litwatch.api.dashboard.get_command_hub)"
cd ../.. && bench restart
curl -G "http://litwatch.local:8000/api/method/litwatch.api.dashboard.get_command_hub" \
  -H "Authorization: token YOUR_API_KEY:YOUR_API_SECRET"
cd apps/litwatch && git push upstream feature/command-hub-api
gh repo set-default Sarvesh23923/litwatch-frappe-backend
gh pr create --base shahina --head feature/command-hub-api \
  --title "Command Hub dashboard API" --body "One GET endpoint for all Command Hub metrics."