# Video Downloader Portable

Programma portatile (un solo .exe, nessuna installazione) per scaricare video incollando il link.

## Uso
1. Avvia `VideoDownloader.exe`.
2. Incolla uno o più link (uno per riga): il sito e la modalità di download vengono riconosciuti subito.
3. Scegli cartella e qualità, premi **Scarica**. La barra mostra percentuale, dimensione, velocità ed ETA.

## Modalità di download
| Sito | Modalità |
|---|---|
| xhamster.com, eporner.com, pornhub, xvideos, xnxx, spankbang, redtube, youporn, tube8, beeg, tnaflix, drtuber, txxx, thisvid, youjizz, ... | estrattore nativo yt-dlp |
| faplane.com, ashemaletube.com | scraper dedicato (cerca mp4/m3u8 nella pagina) |
| qualunque altro sito | estrattore generico yt-dlp, poi scraper HTML5 |

## File accanto all'exe (tutto resta nella cartella, quindi è portatile)
- `settings.json` – impostazioni salvate
- `Downloads\` – cartella predefinita dei video
- `ffmpeg.exe` – *opzionale*: serve per unire audio+video separati e ottenere la qualità massima
- `cookies.txt` – *opzionale*: cookie in formato Netscape, usati automaticamente
- `engine\` – creata da **Aggiorna motore** (nuova versione di yt-dlp senza ricompilare)

## Siti protetti (es. Cloudflare)
Se un sito risponde "bloccato": aprilo nel tuo browser, poi seleziona quel browser in
**Cookie da browser** (o esporta un `cookies.txt`) e riprova.

## Compilare
```
powershell -ExecutionPolicy Bypass -File build.ps1            # solo exe
powershell -ExecutionPolicy Bypass -File build.ps1 -WithFfmpeg # exe + ffmpeg.exe
```
