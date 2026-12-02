# Phone Upload (QR Code)

Send photos or PDFs straight from your phone's camera or gallery to OCR Plus over your local Wi-Fi — nothing goes to the internet.

## Requirements

- Your phone and this computer must be connected to the **same Wi-Fi network** (or local LAN).
- **Do not use Phone upload on public Wi-Fi** (such as cafes, airports, or hotels). Phone upload uses plain HTTP on your local network so your phone's camera opens smoothly without certificate errors; anyone on the same untrusted network could see unencrypted traffic. Use it only on a trusted office or home Wi-Fi.

## Steps

1. On your computer, click **Phone upload** in the top bar next to **+ Upload Document**.

![Phone upload QR dialog](images/phone-qr.png)

2. Choose the **Default mode on phone** (**Photo of a document**, **Printed document**, or **Handwritten notes**) and how long the QR link should stay active (**5 / 15 / 30 / 60 minutes**).
3. The first time you start Phone upload, Windows Defender Firewall may ask whether to allow Python to communicate on networks. Tick **Private networks** only (leave Public networks unticked), then click **Allow**.
4. Open your phone's camera app and scan the QR code.
   - If your phone fails to connect and a **Network** dropdown is shown in the dialog, pick the IP address matching your Wi-Fi router (usually `192.168.x.x`) and scan again.
5. On your phone, tap **Take photo** (to use the camera) or **Choose from gallery / files**, and wait for **Sent ✓ — it's on your computer now**.

![Mobile phone send page](images/phone-mobile.png)

6. Moments later, a notification (**New photo from phone — Open**) appears on your computer and the document is added to your runs list automatically.
7. Click **Stop** when you finish (or close the dialog and let the timer run out).

## Why Codes Expire

- Every QR code contains a random one-session token that works only until its countdown reaches zero (15 minutes by default) or until **20 uploads** have been received.
- Clicking **New code** or **Stop** immediately invalidates the old link and shuts down the phone upload listener. Only the desktop stays running on `127.0.0.1`.

## Note for iPhone Users (HEIC Photos)

OCR Plus accepts **JPEG**, **PNG**, and **PDF** files. If your iPhone sends a **HEIC** photo, you will see an error telling you to switch formats:

- Open **Settings → Camera → Formats** on your iPhone and pick **Most Compatible** (JPEG), then take the photo again.
