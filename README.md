# ChatujmeGW

[![Python 3.8+](https://img.shields.io/badge/Python-3.8+-blue.svg)](https://python.org)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED.svg)](https://www.docker.com/)

IRC Gateway pro [Chatujme.cz](https://chatujme.cz) — připojte se k chatu pomocí libovolného IRC klienta (HexChat, mIRC, irssi, WeeChat a další). Gateway komunikuje s Chatujme.cz API (`api.chatujme.cz/irc`) a překládá IRC protokol na volání interního API.

## Veřejná IRC brána

Chatujme.cz provozuje veřejnou instanci této brány:

| | |
|---|---|
| **Server** | `irc.chatujme.cz` |
| **Port** | `6667` |
| **Port SSL/TLS** | `6697` |

Pro přihlášení použijte `NICK`, `USER` a `PASS`. Jako uživatelské jméno vyplňte přezdívku účtu na Chatujme.cz. Účet si založte na [webu](https://chatujme.cz/registrace).

TLS mezi klientem a bránou je volitelné. Pro přihlášení přes internet doporučujeme TLS na portu 6697. Brána se s API Chatujme.cz vždy spojuje přes HTTPS.

Místnosti se adresují číslem: `/join #12345` (číslo místnosti z webu).

## Doporučené IRC klienty

| Platforma | Klient |
|-----------|--------|
| **Windows** | [HexChat](https://hexchat.github.io/), [mIRC](https://www.mirc.com/) |
| **macOS** | [HexChat](https://hexchat.github.io/), [Textual](https://codeux.com/textual/) |
| **Linux** | [HexChat](https://hexchat.github.io/), [WeeChat](https://weechat.org/), [Irssi](https://irssi.org/) |
| **Android** | [Revolution IRC](https://play.google.com/store/apps/details?id=io.mrarm.irc) |
| **iOS** | [Palaver](https://apps.apple.com/app/palaver/id538073623) |

---

## Self-hosting

### Požadavky

- **Python** 3.8+
- Žádné externí závislosti (pouze stdlib)

### Struktura kódu

```
chatujmegw.py                  launcher (kompatibilita; ekvivalent: PYTHONPATH=src python -m chatujmegw)
src/chatujmegw/
├── cli.py                     argparse + bootstrap procesu
├── config.py                  konstanty a runtime nastavení
├── util.py                    logování, sanitizace, validace
├── state.py                   sdílený stav (registry spojení, rate limiting)
├── models.py                  datové třídy (User, Channel, ChannelMember)
├── numerics.py                RFC numerické kódy, MOTD banner
├── api.py                     HTTP transport na api.chatujme.cz/irc
├── textfilters.py             překlad HTML zpráv na IRC text
├── session.py                 jádro session: login, místnosti, dispatch
├── capabilities.py, sasl.py   vyjednání IRCv3 a přihlášení přes SASL
├── queries.py, monitor.py     WHO, WHOX, ISON a sledování dostupnosti
├── delivery.py, history.py    potvrzení, dělení zpráv a dotazy na historii
├── commands/                  handlery IRC příkazů
│   ├── auth.py                CAP, NICK, USER, PASS, NickServ
│   ├── rooms.py               JOIN, PART, LIST, NAMES, MODE, TOPIC, KICK
│   ├── messaging.py           PRIVMSG/NOTICE + CTCP
│   ├── info.py                PING/PONG, VERSION, MOTD, WHOIS, USERHOST, HELP, TIME, LUSERS
│   └── presence.py            AWAY, QUIT, IDLER
├── poller.py                  vlákna (message poller, janitor)
└── server.py                  TCP/SSL listenery
tests/                         unit testy (unittest, bez sítě)
packaging/pyi_entry.py         vstup pro PyInstaller build
```

### Testy

```bash
python -m unittest discover -v
```

Testy běží automaticky v CI (GitHub Actions) na Linuxu i Windows, Python 3.8 a 3.12.

### Spuštění

```bash
# Plain IRC na portu 6667
python3 chatujmegw.py

# S debug výstupem
python3 chatujmegw.py --port 6667 --listen 0.0.0.0 --debug 1

# SSL/TLS na jednom portu
python3 chatujmegw.py --ssl --ssl-cert cert.pem --ssl-key key.pem --port 6697

# Dual-port režim (plain 6667 + SSL 6697)
python3 chatujmegw.py --port 6667 --ssl-port 6697 --ssl-cert cert.pem --ssl-key key.pem
```

### Parametry

| Parametr | Popis | Výchozí |
|----------|-------|---------|
| `--port` | Port pro naslouchání | `6667` |
| `--listen` | Bind adresa | `127.0.0.1` (pouze localhost; pro přístup zvenčí `0.0.0.0`) |
| `--debug` | Debug úroveň (0–2) | `0` |
| `--ssl` | SSL/TLS na hlavním portu | — |
| `--ssl-port` | Druhý port pro SSL (dual-port mód) | — |
| `--ssl-cert` | Cesta k SSL certifikátu (PEM) | — |
| `--ssl-key` | Cesta k SSL privátnímu klíči (PEM) | — |

### Ladění rate-limitů (env)

| Proměnná | Popis | Výchozí |
|----------|-------|---------|
| `CHATUJMEGW_MAX_CONN_PER_IP` | Max spojení z jedné IP za okno | `5` |
| `CHATUJMEGW_CONN_WINDOW` | Délka okna (s) | `60` |
| `CHATUJMEGW_MAX_CMD_PER_SEC` | Max příkazů/s na spojení | `10` |
| `CHATUJMEGW_MAX_CLIENTS` | Max souběžných klientů | `378` |

### SSL/TLS

Minimální verze TLS 1.2. Self-signed certifikát pro testování:

```bash
openssl req -x509 -newkey rsa:2048 -keyout key.pem -out cert.pem -days 365 -nodes \
  -subj "/CN=chatujme.cz/O=ChatujmeGW/C=CZ"
```

### Docker

```bash
# Docker Compose
docker compose up -d

# Manuální build
docker build -t chatujmegw .
docker run -d -p 6667:6667 -p 6697:6697 --restart always --name chatujmegw chatujmegw
```

Samotné mapování portu 6697 TLS nezapíná. Pro TLS uložte platný certifikát,
řetězec a privátní klíč do `certs/server.pem` (PEM), nastavte adresáři práva
`750` a souboru `640`, vlastník `root` a skupina podle `id -g` uživatele
kontejneru. V `.env` nastavte `CHATUJMEGW_TLS_HOSTNAME` na jméno certifikátu:

```bash
docker compose -f docker-compose.yml -f docker-compose.tls.yml up -d --build
```

TLS varianta kontroluje handshake, jméno certifikátu a IRC odpověď na obou
portech. Certifikát musí být obnovován a po změně znovu načten restartem brány.

Pro certifikáty spravované na jiném serveru lze použít `scripts/sync_tls.py`.
Použijte samostatný SSH klíč, jehož veřejná část má na zdroji v `authorized_keys`
omezení `restrict,command="cat /cesta/fullchain.pem /cesta/privkey.pem"`.
Klíč tím dovolí pouze čtení tohoto certifikátu. Předem ověřte SSH host key.
Skript ověřuje důvěryhodnost řetězce, jméno, platnost a shodu klíče, při změně
atomicky vymění soubor a restartuje kontejner. Beze změny jej nerestartuje.

Jednotky `packaging/chatujmegw-tls.{service,timer}` počítají s instalací do
`/opt/ChatujmeGW`. Do `/etc/default/chatujmegw-tls` nastavte
`CHATUJMEGW_TLS_SOURCE` (SSH cíl), `CHATUJMEGW_TLS_IDENTITY` (cesta ke klíči)
a `CHATUJMEGW_TLS_HOSTNAME`. Jednotky nainstalujte do `/etc/systemd/system`,
spusťte `systemctl daemon-reload` a `systemctl enable --now chatujmegw-tls.timer`.
Obnova na zdrojovém serveru musí mít vlastní plánovač. Klíče, certifikáty
a nastavení konkrétního serveru nepatří do repozitáře.

### Build EXE (Windows)

```bash
pip install pyinstaller
pyinstaller --onefile --console --icon=chatujme.ico --paths src --name chatujmegw packaging/pyi_entry.py
```

Pro Windows si můžete [stáhnout chatujmegw.exe z posledního vydání](https://github.com/Chatujme/ChatujmeGW/releases/latest/download/chatujmegw.exe).
GitHub Actions sestaví EXE při odeslání tagu `v*`. V repozitáři je také samostatně sestavená kopie `dist/chatujmegw.exe`.

---

## Podporované IRC příkazy

### Základní

| Příkaz | Popis |
|--------|-------|
| `NICK` | Nastavení nicku |
| `PASS` | Heslo k účtu |
| `USER` | Uživatelské jméno |
| `JOIN #15,#20` / `JOIN 0` | Vstup do místností podle čísla / odchod ze všech místností |
| `PART #15,#20` | Odchod z jedné nebo více místností |
| `PRIVMSG #id :text` | Zpráva do místnosti |
| `PRIVMSG nick :text` | Soukromá zpráva po vstupu alespoň do jedné místnosti |
| `NOTICE nick :text` | Zpráva bez automatické odpovědi |
| `LIST` / `LIST #15,#20` | Všechny nebo vybrané místnosti |
| `WHO #id` / `WHO #id %tnf,1` | Uživatelé v místnosti nebo vybrané údaje přes WHOX |
| `WHOIS [server] nick` | Informace o uživateli a společných místnostech |
| `NAMES #id` | Seznam uživatelů |
| `AWAY :text` | Zveřejní text ve všech připojených místnostech a opakuje ho každých 30 minut. Stav zruší `AWAY`, `AWAY :` nebo úspěšně odeslaná zpráva přes `PRIVMSG`. |
| `QUIT` | Odpojení |
| `PING` / `PONG` | Keepalive |
| `CAP LS 302` | Nabídka rozšíření IRCv3 |
| `VERSION` | Verze serveru |
| `USERHOST nick` | Stav a adresa až pěti uživatelů |
| `ISON nick1 nick2` | Kdo z uvedených uživatelů je ve společných místnostech |
| `MONITOR + nick1,nick2` | Sledování až 100 přezdívek ve společných místnostech. `-` odebere, `L` vypíše seznam, `S` stav a `C` seznam smaže. |
| `HELP [příkaz]` / `TIME` / `LUSERS` | Nápověda, čas a počty klientů a místností této brány |
| `MOTD` | Message of the Day |

### IRCv3

Po `CAP LS 302` nebo `CAP REQ` brána čeká s dokončením přihlášení na `CAP END`. Příkaz `CAP LIST` vypíše rozšíření zapnutá pro dané spojení.

- `multi-prefix` zobrazí všechny role u přezdívky. `away-notify` hlásí změny stavu klientů připojených ke stejné bráně ve společných místnostech.
- `echo-message` vrátí odeslanou zprávu po přijetí požadavku API. Příkazy `PRIVMSG` a `NOTICE` přijmou až čtyři cíle oddělené čárkou.
- `server-time` přidá čas zprávy. `message-tags` přidá identifikátor `msgid`. API nepřenáší vlastní značky klientů, což brána oznamuje pomocí `CLIENTTAGDENY=*`.
- `draft/chathistory` umožňuje číst veřejné zprávy a akce v připojených místnostech. Například `CHATHISTORY LATEST #15 * 10` vyžádá posledních deset. API vrací nejvýše 30 položek včetně systémových a soukromých zpráv, které brána z historie vynechá. S `batch` klient pozná začátek a konec odpovědi.
- Na spojení s TLS lze místo `PASS` použít `SASL PLAIN`. Pro účet s dvoufázovým ověřením použijte aplikační heslo.

### Správce místnosti (OP)

| Příkaz | Popis |
|--------|-------|
| `KICK #id nick :důvod` | Vykopnutí uživatele |
| `MODE #id +h nick` / `MODE #id +o nick` | Předání dočasného správce. Brána oznámí novou roli jako `+h` po potvrzení chatem. |
| `TOPIC #id :text` / `TOPIC #id :` | Změna nebo smazání popisu místnosti |

### NickServ / Registrace

| Příkaz | Popis |
|--------|-------|
| `NICKSERV IDENTIFY` / `NS ID` | Již přihlášen přes PASS |
| `NICKSERV REGISTER` / `REGISTER` | Přesměruje na web registraci |

### SMILES (zobrazení smajlíků)

| Příkaz | Popis |
|--------|-------|
| `SMILES` / `SMILES STATUS` | Aktuální režim + nápověda |
| `SMILES TEXT` | Popis smajlíku z webu (aria-label), jinak kód `*ID*` (výchozí) |
| `SMILES CODE` | Vždy kód `*ID*` (lze poslat zpět do chatu) |
| `SMILES URL` | URL obrázku |
| `SMILES HIDE` | Smajlíky skrýt |

### IDLER (anti-idle)

| Příkaz | Popis |
|--------|-------|
| `IDLER ON` / `OFF` | Zapnout/vypnout |
| `IDLER STATUS` | Aktuální nastavení |
| `IDLER TIME <s>` | Interval nečinnosti (výchozí: 2400 s = 40 min) |
| `IDLER TEXT <texty>` | Zprávy oddělené čárkou (výchozí: `.`, `..`, `AFK`) |

### CTCP

`VERSION`, `PING`, `TIME`, `ACTION` (/me)

### Symboly u jmen

| Symbol | Význam |
|--------|--------|
| `@` | Operátor místnosti |
| `%` | Half-op (omezená práva) |
| `+` | Voice |

---

## Bezpečnostní funkce

- Rate limiting: max 5 spojení/IP za 60 s, max 10 příkazů/s na spojení
- Max 378 současných spojení
- Validace nicku (4–23 znaků, `a-z 0-9 - _`, musí začínat písmenem)
- Validace room ID (číselné, max 999999)
- IRC protocol injection prevence (sanitizace CRLF, null bytes)
- Maskování hesel a tokenů v logu
- In-memory cookies (žádné soubory)
- API komunikace výhradně přes HTTPS
- TLS 1.2+ pro SSL spojení

---

## RFC kompatibilita

Brána podporuje část [IRC protokolu](https://modern.ircdocs.horse/) a vybraná [rozšíření IRCv3](https://ircv3.net/irc/).

<details>
<summary>Numerické kódy (35+)</summary>

| Kód | Název | Popis |
|-----|-------|-------|
| 001 | RPL_WELCOME | Uvítací zpráva |
| 002 | RPL_YOURHOST | Info o serveru |
| 003 | RPL_CREATED | Datum vytvoření |
| 004 | RPL_MYINFO | Info o serveru |
| 005 | RPL_ISUPPORT | Vlastnosti brány, role a limity |
| 301 | RPL_AWAY | Uživatel je pryč |
| 302 | RPL_USERHOST | Host uživatele |
| 305 | RPL_UNAWAY | Již nejsi pryč |
| 306 | RPL_NOWAWAY | Jsi označen jako pryč |
| 311 | RPL_WHOISUSER | WHOIS info |
| 312 | RPL_WHOISSERVER | WHOIS server |
| 315 | RPL_ENDOFWHO | Konec WHO |
| 318 | RPL_ENDOFWHOIS | Konec WHOIS |
| 319 | RPL_WHOISCHANNELS | WHOIS místnosti |
| 321 | RPL_LISTSTART | Začátek LIST |
| 322 | RPL_LIST | Položka LIST |
| 323 | RPL_LISTEND | Konec LIST |
| 324 | RPL_CHANNELMODEIS | Módy místnosti |
| 331 | RPL_NOTOPIC | Bez tématu |
| 332 | RPL_TOPIC | Téma místnosti |
| 351 | RPL_VERSION | Verze serveru |
| 352 | RPL_WHOREPLY | WHO odpověď |
| 353 | RPL_NAMREPLY | Seznam uživatelů |
| 354 | RPL_WHOSPCRPL | Odpověď WHOX |
| 366 | RPL_ENDOFNAMES | Konec NAMES |
| 368 | RPL_ENDOFBANLIST | Konec ban listu |
| 372 | RPL_MOTD | MOTD řádek |
| 375 | RPL_MOTDSTART | Začátek MOTD |
| 376 | RPL_ENDOFMOTD | Konec MOTD |
| 401 | ERR_NOSUCHNICK | Nick neexistuje |
| 403 | ERR_NOSUCHCHANNEL | Místnost neexistuje |
| 421 | ERR_UNKNOWNCOMMAND | Neznámý příkaz |
| 444 | ERR_NOLOGIN | Chyba přihlášení |
| 461 | ERR_NEEDMOREPARAMS | Chybí parametry |
| 474 | ERR_BANNEDFROMCHAN | Zakázán vstup |
| 482 | ERR_CHANOPRIVSNEEDED | Nedostatečná oprávnění |

</details>

---

## Řešení problémů

- **Kódování**: nastavte **UTF-8** v IRC klientu
- **Firewall**: ověřte, že porty 6667/6697 nejsou blokované
- **Timeout**: spojení má 5minutový timeout, PING se posílá každých 60 s

---

## Licence

MIT License

## Autor

**LuRy** — [lury@lury.cz](mailto:lury@lury.cz)

Původní projekt založen na [lidegw](http://sourceforge.net/projects/lidegw/).
