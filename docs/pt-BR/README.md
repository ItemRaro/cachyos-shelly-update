# cachyos-shelly-update

> 🇺🇸 [English version](../../README.md)

Atualizador no estilo do [cachy-update](https://github.com/CachyOS/cachy-update) / [arch-update](https://github.com/Antiz96/arch-update) que usa o **[Shelly](https://github.com/Seafoam-Labs/Shelly-ALPM)** como backend e também atualiza os aplicativos do **[AppMan](https://github.com/ivan-hc/AM)**. Repositórios, AUR, Flatpak, AppImage e AppMan num comando só, com verificação automática e ícone na bandeja.

## O que ele faz

- **`cachyos-shelly-update`** lista as atualizações separadas por origem, pergunta, roda `shelly upgrade all` e depois `appman -u`. Em seguida oferece a limpeza (veja [Limpeza](#limpeza)), mostra os `.pacnew` pendentes e avisa se o kernel mudou.
- **Modular**: na instalação você escolhe as origens que ele cuida (repositórios, AUR, Flatpak, AppImage, AppMan). Só essas são verificadas, atualizadas e limpas; uma origem deixada de fora nunca é mexida, mesmo com a ferramenta instalada.
- **Verificação automática**: a bandeja verifica assim que abre (no login, ou quando você a abre), tentando de novo por até 10 minutos enquanto a rede não sobe; depois um timer do systemd roda `cachyos-shelly-update --check` a cada hora (ou a cada 3, 6, 12 ou 24 horas: menu da bandeja > Check interval). Uma verificação sem resposta (sem rede, espelho ou AUR fora do ar) mantém as últimas atualizações conhecidas em vez de mostrar o sistema como atualizado. Quando surge atualização nova, aparece uma notificação. As verificações nunca pegam a trava do banco do pacman (veja [Sem travas](#sem-travas)), então não atrapalham o pacman, o Shelly ou o yay.
- **Bandeja**: tem a aparência e o comportamento da do cachy-update: os mesmos ícones, seguindo `TrayIconStyle`, `ColorblindMode` e `ShowTrayWhenRelevant` do `arch-update.conf`, e o mesmo menu.
  - Clique esquerdo abre o atualizador no seu emulador de terminal padrão (veja [Terminal](#terminal)).
  - Clique direito mostra o número de atualizações, uma entrada por origem com a contagem (Packages, AUR, Flatpak, AppImage, AppMan; só as que têm atualizações), a última e a próxima verificação, e "Run CachyOS-Shelly-Update", "Check for updates" e "Exit".

As mensagens do programa são em inglês; os atalhos do menu e da bandeja aparecem em português.

### Limpeza

Depois da atualização (e também quando não havia nada para atualizar, como no cachy-update), cada origem escolhida é limpa pela própria ferramenta:

| Origem | O que roda | O que remove |
|---|---|---|
| Repositórios, AUR | `shelly purify standard --orphans --cache=1` (`--orphans` só quando o `pacman -Qdtq` lista algum: sem isso o Shelly falha) | pacotes órfãos, versões antigas no cache do pacman (mantém 1 de cada), downloads corrompidos |
| AUR | acrescenta `--aur-cache`, **só se você disser sim** (padrão: não) | o cache de compilação do AUR do Shelly: fontes e builds, baixados de novo na próxima atualização do AUR |
| Flatpak | `shelly purify flatpak` | runtimes e extensões sem uso |
| AppMan | `appman -c`, perguntado (padrão: sim) | o cache do AppMan, arquivos de cache dos apps, atalhos de apps removidos, links quebrados em `~/.local/bin`, módulos antigos |

O Shelly lista o que removeria e pergunta antes de remover. A etapa de cache do próprio upgrade é desligada (`--disable-cache-clean`), então o cache é limpo uma vez só, aqui. Precisa do Shelly 3.2.0 ou mais novo. Com `-y` nada é removido: os comandos são mostrados. `--no-cleanup` pula a limpeza. Se o purify do Shelly falhar, o atualizador oferece o pacman no lugar (`sudo pacman -Rns <órfãos>`, `sudo pacman -Scc`; os dois perguntam antes de remover).

### AppMan

O AppMan não tem um comando "só verificar": o `appman -u` já baixa tudo. Para listar as atualizações do AppMan sem aplicar, o cachyos-shelly-update roda só a primeira parte do script `AM-updater` de cada app, a que lê a versão instalada e pergunta a última versão para a origem, e para antes do download. Isso funciona com os scripts gerados pelos modelos do AppMan (hoje, 10.204 dos 10.206 apps do catálogo). Apps com scripts fora desse padrão ficam fora da lista, mas continuam sendo atualizados pelo `appman -u`. Os apps são verificados 8 por vez, cada um com limite de 30 segundos (`CACHYOS_SHELLY_UPDATE_PROBE_TIMEOUT`); uma verificação que estoura o tempo é encerrada junto com tudo o que ela iniciou.

### Terminal

A bandeja abre o atualizador no emulador de terminal que você usa, procurado nesta ordem:

1. `CACHYOS_SHELLY_UPDATE_TERMINAL`, se definido (ex.: `kitty --single-instance`)
2. no KDE Plasma, o escolhido em Configurações do Sistema > Aplicativos padrão > Emulador de terminal (`TerminalService` ou `TerminalApplication` no seu `kdeglobals`, senão o padrão da distribuição em `/etc/xdg/kdeglobals`)
3. `xdg-terminal-exec`, o lançador de terminal padrão do freedesktop (GNOME, Hyprland e outros)
4. os arquivos de preferência `xdg-terminals.list` do freedesktop, mesmo sem o `xdg-terminal-exec` instalado
5. `$TERMINAL`
6. `x-terminal-emulator`
7. o terminal do próprio ambiente (Konsole no KDE, Ptyxis/Console/GNOME Terminal no GNOME, Xfce Terminal, ...)
8. o terminal que a distribuição instalou: os aplicativos instalados da categoria TerminalEmulator, a mesma busca que o próprio Plasma faz quando nada está configurado (no CachyOS KDE sem Konsole, o Alacritty dele)
9. o primeiro instalado entre Konsole, Ghostty, kitty, Alacritty, foot, WezTerm, Ptyxis, Console, GNOME Terminal, Xfce Terminal e xterm

### Sem travas

- Repositórios: o `checkupdates` sincroniza uma cópia temporária dos bancos, como o arch-update. A verificação de repositórios do próprio Shelly sincroniza os bancos de verdade, o que pega a trava do pacman, então ela nunca é usada.
- AUR e AppImage: `shelly list-updates ... --json`, que só lê o banco de pacotes local. A saída em JSON é usada porque a saída normal do Shelly é uma tabela formatada.
- Flatpak e AppMan não envolvem o pacman.

Se você começar uma atualização enquanto uma verificação roda em segundo plano, ela espera a verificação terminar (até 5 minutos, `CACHYOS_SHELLY_UPDATE_LOCK_TIMEOUT`) em vez de falhar.

### Desempenho

As origens são verificadas em paralelo (as chamadas do Shelly continuam uma depois da outra), então uma verificação demora mais ou menos o tempo da origem mais lenta, e não a soma de todas. O código é pré-compilado na instalação e o CLI inicia o Python sem o `site` (`-I -S`), então a verificação do timer custa pouco mais que os comandos que ela roda.

O AppMan é ignorado quando não está instalado ou nunca foi configurado (sem `~/.config/appman/appman-config`). Use `--no-appman` para desligá-lo.

## Instalação

```bash
git clone <url-deste-repo> cachyos-shelly-update
cd cachyos-shelly-update
./install.sh install
```

Rode como **usuário normal**: o script pede o `sudo` quando precisa, e o `yay` e o AppMan não rodam como root.

O instalador:

1. Pergunta se é para instalar o **yay** quando não há um ajudante do AUR (yay ou paru): pelos repositórios (o CachyOS tem), ou compilado do AUR (`yay-bin`) se não tiver.
2. Verifica ou instala as dependências: `shelly`, `python`, `pacman-contrib`, `libnotify` e `curl`, além das ferramentas que o AppMan usa para descompactar apps (`wget`, `unzip`, `7zip`, `binutils`, `file`, `xz`; opcionais).
   Primeiro procura nos repositórios (o CachyOS já tem o Shelly). Se um pacote não estiver lá e o yay ou o paru estiver instalado, usa a versão `-bin` do AUR. Pacotes que só *fornecem* a dependência, como o `shelly-bin`, também contam.
3. Mostra a lista de **origens de atualização** (repositórios, AUR, Flatpak, AppImage, AppMan): alterne com os números, Enter aplica. O que está instalado já vem marcado. Uma origem marcada cuja ferramenta falta é oferecida para instalar:
   - o **Flatpak**, com o backend de Flatpak do Shelly e o repositório **Flathub**;
   - o **AppMan**, em `~/.local/bin/appman`, do mesmo jeito que o instalador oficial dele. Ele não é configurado: o primeiro `appman -i <app>` pergunta onde guardar os apps.

   Uma origem deixada de fora continua desligada mesmo com a ferramenta instalada. A escolha fica em `/opt/cachyos-shelly-update/sources` e o `update` a mantém; `install.sh sources` mostra a lista de novo.
5. Copia os arquivos para **`/opt/cachyos-shelly-update`**. A instalação não depende do repositório, então o clone pode ser apagado depois.
6. Cria o virtualenv Python do projeto em `/opt/cachyos-shelly-update/.venv` com a dependência da bandeja (PyQt6, fixada no `requirements.txt`), sem instalar nada no Python do sistema. O comando e a bandeja rodam nele. O comando só usa a biblioteca padrão, então se o virtualenv quebrar (o Python dele sumiu, uma reconstrução falhou) ele roda no `python3` do sistema, e a verificação de hora em hora continua funcionando. Um hook do pacman reconstrói o virtualenv e o código pré-compilado quando o pacote `python` muda de versão.
7. Cria o link `/usr/local/bin/cachyos-shelly-update`, o atalho no menu de aplicativos, o autostart da bandeja e o timer do systemd de usuário.
8. Desliga o cachy-update, para não ficar com dois ícones na bandeja e duas verificações: o timer dele (do usuário ou de todos os usuários), a bandeja no login e a bandeja que estiver rodando. O pacote e os arquivos dele não são mexidos; a bandeja é desligada para o seu usuário com um arquivo `~/.config/autostart/arch-update-tray.desktop` contendo `Hidden=true` (se você já tinha esse arquivo, ele é guardado). O que estava ligado fica registrado.

## Atualizar e remover

```bash
/opt/cachyos-shelly-update/install.sh update              # baixa a versão nova do git e reinstala
/opt/cachyos-shelly-update/install.sh sources             # escolhe as origens de novo
/opt/cachyos-shelly-update/install.sh uninstall           # remove (as dependências continuam)
/opt/cachyos-shelly-update/install.sh uninstall --purge   # também apaga seu estado/config e oferece
                                                          # remover os pacotes e o AppMan que ele instalou
/opt/cachyos-shelly-update/install.sh status              # versão, dependências, virtualenv, timer e bandeja
```

O `update` usa a URL do `origin` gravada na instalação. Para trocar a origem, rode com `CACHYOS_SHELLY_UPDATE_REPO=<url>`. Se você rodar o `update` de dentro de um clone, ele faz `git pull` e reinstala.

Qualquer versão instalada consegue atualizar para a mais recente: o `install.sh` instalado baixa a versão nova e roda o instalador novo, que transforma o que uma versão antiga deixou exatamente no que uma instalação nova daria. Arquivos que a versão nova não instala mais são removidos (o instalador guarda a lista do que pôs onde, em `/opt/cachyos-shelly-update/installed-files`), o virtualenv só é reconstruído quando o `requirements.txt` ou a versão do Python mudaram, o código é recompilado, as unidades do systemd são recarregadas e a bandeja em execução é reiniciada com o código novo, na sessão dela, mesmo quando o update roda de um TTY, SSH ou `sudo`. Suas configurações, o estado e os registros do instalador são mantidos. O CI confere isso para cada versão anterior (`tests/self_update.sh`).

A remoção sempre apaga o virtualenv junto com o resto de `/opt/cachyos-shelly-update`. Se o cachy-update estava ligado antes da instalação, ela pergunta se é para religá-lo (padrão: sim) e restaura exatamente o que estava ligado, inclusive o seu arquivo de autostart. Com `--purge`, ela também oferece remover o que o instalador adicionou: só os pacotes que ele mesmo instalou (cada um fica se outro pacote ainda precisar dele) e o AppMan, se foi ele que baixou. Os apps que você instalou com o AppMan nunca são mexidos.

`-y` / `--yes` responde tudo automaticamente (o pacman e o yay recebem `--noconfirm`); sem uma escolha salva, marca toda origem que você não recusou antes e instala as ferramentas dela.

## Uso

| Comando | Descrição |
|---|---|
| `cachyos-shelly-update` | lista, pergunta e atualiza |
| `cachyos-shelly-update -l` | só lista |
| `cachyos-shelly-update -y` | atualiza sem perguntar |
| `cachyos-shelly-update -c` | verificação silenciosa (a da bandeja; sai com 1 quando uma origem não pôde ser verificada) |
| `cachyos-shelly-update -c --skip-recent` | a do timer: a mesma, pulada se a última verificação tem menos de 10 minutos |
| `cachyos-shelly-update --tray` | inicia o ícone da bandeja |
| `cachyos-shelly-update --interval [1\|3\|6\|12\|24]` | mostra ou define as horas entre as verificações automáticas |
| `--no-repo` `--no-aur` `--no-flatpak` `--no-appimage` `--no-appman` `--no-devel` | pulam origens (além da escolha do instalador) |
| `--no-cleanup` | não oferece a limpeza |

Para deixar opções fixas, crie `~/.config/cachyos-shelly-update/cachyos-shelly-update.conf` com uma opção por linha. Há um exemplo em `/opt/cachyos-shelly-update/cachyos-shelly-update.conf.example`.

Para mudar o intervalo de verificação, use o menu da bandeja (Check interval: a cada 1, 3, 6, 12 ou 24 horas) ou `cachyos-shelly-update --interval 6`. Fica salvo por usuário como um drop-in do systemd, `~/.config/systemd/user/cachyos-shelly-update.timer.d/interval.conf`, é mantido nas atualizações e removido na desinstalação.

## Estrutura

```
install.sh                         instalar / atualizar / remover / status
VERSION                            aumente a cada release (o update compara com isto)
requirements.txt                   dependências Python da bandeja (fixadas)
requirements-dev.txt               ferramentas de CI e desenvolvimento: ruff, mypy, pytest (fixadas)
ruff.toml, mypy.ini                regras de lint e configuração da checagem de tipos
src/cachyos-shelly-update          lançador (sh): o Python do venv, ou o python3 se o venv quebrar
src/shellyupdate/                  o pacote Python:
  core.py                          caminhos, origens, arquivos de estado e textos usados pelo CLI e pela bandeja
  sources.py                       as verificações (repositórios, AUR, Flatpak, AppImage, AppMan)
  cli.py                           o atualizador de linha de comando
  terminal.py                      encontra o emulador de terminal padrão
  tray.py                          ícone da bandeja (PyQt6)
data/                              .desktop, unidades systemd, hook do pacman e exemplo de config
tests/                             testes rodados no CI (não mexem no sistema)
docs/pt-BR/                        documentação em português
```

## Testes e CI

O pipeline do GitLab roda em todo merge request e em todo push na `main`:

- **lint**: `shellcheck` no `install.sh`, no lançador e nos scripts de teste; `ruff` no Python (regras em `ruff.toml`); `mypy`, estrito no pacote (toda função tipada) e no código dos testes (`mypy.ini`); e validação dos `.desktop` e das unidades systemd.
- **test**: `tests/test_units.py` (rodado com pytest, para o merge request mostrar o relatório dos testes e a cobertura dos testes unitários) testa as partes do pacote (a sonda do AppMan e o limite de tempo, as verificações em paralelo, opções, ícones, a busca do terminal). `tests/smoke.sh` roda o atualizador de verdade contra um `shelly` e um `appman` falsos, com HOME temporário e sem sudo, incluindo apps do AppMan em cada formato de modelo. `tests/cachy_update_handoff.sh` confere, com um `systemctl` falso, que a instalação desliga o cachy-update e que a remoção religa exatamente o que estava ligado; `tests/installer_tools.sh` confere as ferramentas opcionais (yay, Flatpak + Flathub, AppMan). `tests/self_update.sh` instala cada versão anterior do histórico do git, atualiza com o próprio `install.sh update` dela e confere que o resultado é igual a uma instalação nova (arquivos, venv, unidades, reinício da bandeja, estado), além do fallback do lançador para o `python3`. `tests/tray_smoke.py` monta a bandeja e o menu sem tela, e confere que "Run" abre o terminal padrão do KDE.

Para rodar localmente:

```bash
shellcheck install.sh tests/*.sh src/cachyos-shelly-update
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
mypy
PYTHONPATH=src python -m pytest tests/test_units.py   # ou: python -m unittest discover -s tests
bash tests/smoke.sh
bash tests/cachy_update_handoff.sh
bash tests/installer_tools.sh
bash tests/self_update.sh         # num container: como root, roda com um usuário descartável
PYTHONPATH=src QT_QPA_PLATFORM=offscreen python tests/tray_smoke.py
```

## Arquivos instalados

| Caminho | Conteúdo |
|---|---|
| `/opt/cachyos-shelly-update/` | programa, `install.sh`, `VERSION`, `REPO`, o virtualenv `.venv`, `installed-files` (o que o instalador pôs onde), `sources` (as origens escolhidas) |
| `/usr/local/bin/cachyos-shelly-update` | link para o comando |
| `/usr/local/share/applications/cachyos-shelly-update.desktop` | atalho no menu |
| `/etc/xdg/autostart/cachyos-shelly-update-tray.desktop` | bandeja ao iniciar a sessão |
| `/etc/systemd/user/cachyos-shelly-update.{service,timer}` | verificação automática |
| `/etc/pacman.d/hooks/cachyos-shelly-update-venv.hook` | reconstrói o virtualenv após atualizar o Python |
| `~/.local/bin/appman` | o AppMan, se foi o instalador que baixou |
| `~/.local/state/cachyos-shelly-update/` | estado (atualizações por origem, ícone atual) |

## Histórico de mudanças

Veja o [CHANGELOG](./CHANGELOG.md).
