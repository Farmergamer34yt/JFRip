<img src="static/icon.png" width="96" alt="">

# JFRip

Put a DVD in. JFRip copies it, works out what it is and files it in your Jellyfin library, named the way your library already is.

![The JFRip dashboard](docs/dashboard.png)

- **Finds the drive by itself**, including USB drives plugged in later, and starts when a disc goes in.
- **Movies and TV shows.** It tells them apart, skips menus, extras and "play all" titles, and numbers episodes from where your last disc ended.
- **Learns your folders.** It reads your whole library and copies its style: folder names, season folders, episode names, letter folders and ID tags.
- **Asks when unsure**, and remembers your answer for next time.
- **Never replaces a file** you already have.
- **Original quality**, with every language, subtitle and chapter, or smaller H.264 files if you prefer.

## Which discs it can copy

JFRip copies discs that are **not copy-protected**, such as home movies, discs you made and some independent releases. Most DVDs sold in shops use CSS copy protection. JFRip does not include anything that unlocks it, and tells you when a disc is locked.

In some countries, including the United States, bypassing copy protection can be illegal even for discs you own. Check the rules where you live. If you are allowed to and already have VideoLAN's `libdvdcss.so.2`, JFRip uses it from the `lib` folder inside its settings folder.

## Install on ZimaOS or CasaOS

```bash
curl -fsSL https://raw.githubusercontent.com/Farmergamer34yt/JFRip/main/zimaos-install.sh | sudo bash
```

It loads the server's DVD drivers, asks which folder holds your media and starts the app at `http://SERVER_IP:8490`. Run it again to update. Your settings are kept.

To skip the question, add the folder:

```bash
curl -fsSL https://raw.githubusercontent.com/Farmergamer34yt/JFRip/main/zimaos-install.sh | sudo MEDIA=/DATA/Media bash
```

<details>
<summary>Install from the dashboard instead</summary>

Choose **+ > Install a customized app > Import** and paste [docker-compose.yml](docker-compose.yml). Change `/DATA/Media` to your own media folder first.
</details>

## How it names files

With an empty library, JFRip uses the layout Jellyfin recommends:

```
Movies/The Matrix (1999)/The Matrix (1999).mkv
TV Shows/The Office (2005)/Season 02/The Office - S02E01 - The Dundies.mkv
```

Otherwise it copies the style it sees most. The **Your library** section shows what it learned, with an example. If you have several movie or TV folders, it picks one by genre and by your past corrections. You can also fix the folders under **Settings**.

## Better matches

| Source | Used for | Key |
| --- | --- | --- |
| [TMDB](https://www.themoviedb.org/settings/api) | Movies and TV | Free key, added under **Settings** |
| Wikidata | Movies, without a TMDB key | None |
| TVmaze | TV, without a TMDB key | None |

JFRip files a movie by itself only when the name and the running time both match. TV discs need a season on the disc label. Anything else waits under **Needs your help**, already copied.

This product uses the TMDB API but is not endorsed or certified by TMDB.

## Refresh Jellyfin automatically

In Jellyfin, open **Dashboard > API Keys** and make a key. Add it with your Jellyfin address under **Settings** in JFRip.

## If something goes wrong

- **No drive found:** try another USB port, or a powered hub for slim drives. On the server, `ls /dev/sr*` should list it.
- **Stopped early:** the disc is probably scratched. Clean it and choose **Copy again**.
- **Wrong episode order:** some discs store episodes out of order. Turn off automatic filing to check each disc first.

There is no password, so keep JFRip on your home network or a VPN.
