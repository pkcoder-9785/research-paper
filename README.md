# Paper alerts

Monday se Friday subah 9 baje ke aas-paas arXiv ke naye AI, ML aur coding papers aapke email par.
Ye GitHub Actions par chalta hai. Ise chalne ke liye Claude ya kisi paid API ki zaroorat nahi.

## Setup (ek baar)

1. **Gmail App Password banaiye:** https://myaccount.google.com/apppasswords
   Pehle Google account mein 2-Step Verification on hona chahiye. Office ya school wale account mein ye option nahi dikhta.
2. **GitHub Secrets daaliye:** is repo mein Settings > Secrets and variables > Actions > New repository secret.

   | Name | Value |
   |---|---|
   | `GMAIL` | jis Gmail se email jayega |
   | `GMAIL_APP_PASSWORD` | step 1 wala 16 letters ka password |
   | `EMAIL_TO` | optional: kisi aur address par email chahiye to |

3. **Test kariye:** Actions tab > Paper alerts > Run workflow. Kuch minute mein email aana chahiye.

## Badalna ho to

- **Topics, keywords, papers ki ginti:** `config.toml`
- **Time:** `paper_alerts.py` mein `SEND_AFTER` (email is time ke baad wali pehli koshish par jata hai)

## Dhyan rakhiye

- Email ke liye match hue papers `seen.json` mein save hote hain, isliye dobara nahi aate. Ye file apne aap banti hai.
- Naya paper na ho (jaise arXiv ki chhutti par) to us din email nahi aata.
- GitHub ka schedule aksar ghanton late chalta hai ya chhoot jata hai. Isliye workflow har 2 ghante mein koshish karta hai, par email din mein ek hi baar jata hai.
- Email turant chahiye to Actions tab > Paper alerts > Run workflow dabaiye.
- Run fail ho to Actions tab mein laal nishaan dikhega. Agli run chhoote hue papers bhi dekhti hai, 14 din pichhe tak.
- Google password badalne par App Password band ho jata hai. Naya banakar secret update kariye.
- Repo private rakhiye. Public repo mein 60 din tak koi activity na ho to GitHub schedule band kar deta hai.

## Apne computer par

Python 3.11 ya naya chahiye, aur kuch install nahi karna.

    python paper_alerts.py --preview preview.html    # sirf dekhne ke liye, email nahi jata
    python -m unittest discover -s tests

## Google timer (pakka schedule)

`google-timer.gs` ko [script.google.com](https://script.google.com) par chalaiye. Wo roz subah 9 baje ke aas-paas is workflow ko shuru karta hai. Setup file ke upar likha hai. GitHub token expire ho to naya token `GITHUB_TOKEN` mein daaliye.
