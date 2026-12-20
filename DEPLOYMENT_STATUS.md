# Deployment status

Frontend: https://canteen-f.vercel.app/
Vercel project: https://vercel.com/arm-2756/canteen-f
GitHub: https://github.com/armwinwi3-beep/Canteen-F (main, root vue-project)
Deployed frontend commit: b335a9c

Backend (since 2026-12-20): https://canteen-b.vercel.app
Vercel project: canteen-b (region hnd1, next to the Supabase database). Entrypoint index.py -> customer_app.
GitHub: https://github.com/armwinwi3-beep/Canteen-B (main). Pushing to main deploys.
Secrets live in the Vercel project's Environment Variables.
The frontend reads the backend address from vue-project/.env.production (VITE_API_URL).
Pending: add LINE_MESSAGING_CHANNEL_ACCESS_TOKEN in Vercel, then redeploy, to send LINE order updates.

Old backend on Render (canteen-customer-api) is suspended and no longer used.
The Supabase cron job render-keep-alive is switched off.

Verified: frontend rendered with LINE login button; backend health 200; missing/invalid tokens 401; frontend CORS preflight 200; other origin rejected.
Supabase secret was stored only in Render backend environment with explicit user authorization.

Pending: log in to LINE Developers, set LIFF endpoint to https://canteen-f.vercel.app/ and verify scopes openid/profile. Complete real LINE account login and verify saved customer. LIFF ID: 2010896662-9IK1fj4R. Channel ID: 2010896662.

Customer LIFF authentication is the deployed feature. Ordering and merchant website are still pending implementation.