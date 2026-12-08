# GitHub Runner Spawner

GitHub Actions のジョブが来たときだけ self-hosted runner を 1 ジョブ分起動するツール。
待機中のジョブが無いあいだは新しい runner を起動しない。ジョブを取らなかった runner は `idle_timeout` 秒後に止める。

runner は次の 3 種類のプールから起動する。

- `docker`: この Mac の Docker コンテナ。ジョブごとに新しいコンテナで実行し、終われば破棄する
- `windows`: ssh で接続した Windows 機。同時に 1 ジョブだけ実行し、ジョブの前後に作業フォルダ (`_work`) を削除する
- `host`: ディスパッチャが動いているマシン (macOS / Windows) で、runner を直接起動する。同時に 1 ジョブだけ実行し、ジョブの前後に作業フォルダ (`_work`) を削除する。Xcode でビルドする macOS の runner や、Windows 機で自分のジョブを受け持つディスパッチャに使う

## 動作の流れ

1. 設定した repo ごとに、`queued` と `in_progress` の workflow run のジョブを GitHub API で調べる (ETag 付きで、変化が無い応答は rate limit を消費しない)
2. `queued` のジョブの `runs-on` のラベルをすべて持ち、その repo を対象にするプールを、設定ファイルの順に探す
3. 見つかったプールの空きの範囲で、`POST /repos/{owner}/{repo}/actions/runners/generate-jitconfig` で 1 回限りの JIT 設定を作り、runner を 1 つ起動する
4. runner はジョブを 1 つ実行すると終了し、GitHub 側の登録も消える
5. `idle_timeout` 秒たってもジョブを取らなかった runner (ジョブが取り消された等) は、登録を消して止める

JIT 設定は runner の認証情報なので、ログ・コマンドライン引数・`docker inspect` に出さない。
ディスパッチャは JIT 設定を子プロセスの stdin に書き、受け側 (`pools/docker/entrypoint.sh`・`pools/windows/run-jit.ps1`・`pools/host/run-jit.sh`) は環境変数 `ACTIONS_RUNNER_INPUT_JITCONFIG` に入れて runner を起動する。
runner はこの値をログでマスクし、ジョブの環境変数からは取り除く。

## 安全のための制限

- public の repo では runner を起動しない。起動時に設定の repo がすべて private であることを確かめ、実行中も毎回確かめる。public の repo に self-hosted runner を置くと、他人の pull request のコードがこの Mac や Windows 機で動くため
- プールごとに対象の repo を列挙する。`runs-on: self-hosted` だけのジョブは複数のプールに当てはまるが、そのジョブの repo を対象にしないプールには回らない
- 1 つの設定ファイルに対してディスパッチャは 1 つしか起動できない (同じジョブに runner を二重に起動しないため)。別のマシンでもディスパッチャを動かすときは、同じ repo とラベルの組み合わせを 2 台の対象にしない
- `host` プールのジョブはコンテナに隔離されず、ディスパッチャと同じユーザーで動く。そのユーザーのホームにあるもの (ssh の鍵・keychain・`gh` の認証情報等) をジョブから読めるため、信頼できる repo だけを対象にする

## 必要条件

- [uv](https://docs.astral.sh/uv/) (または Python 3.11 以上)
- [GitHub CLI (gh)](https://cli.github.com/) - 認証済み。対象 repo の admin 権限と `repo` scope が要る
- `docker` プール: Docker (Docker Desktop / [OrbStack](https://orbstack.dev/) 推奨)
- `windows` プール: 次の準備をした Windows 機
  - Mac から鍵認証で `ssh <host>` できる (OpenSSH Server)
  - [actions/runner](https://github.com/actions/runner/releases) の Windows 版 (`actions-runner-win-x64-*.zip`) を、絶対パスのフォルダに展開してある。パスには空白と `` " ' ` $ ; & | < > % ^ `` を含められない (ssh・scp・cmd.exe に渡すため)。`config.cmd` は実行しない
  - ジョブが使うツール (git 等) を入れてある。ジョブは ssh のセッションで動くため、デスクトップ (GUI) は使えない
- `host` プール: ディスパッチャを動かすマシンに、次の準備をする
  - [actions/runner](https://github.com/actions/runner/releases) のそのマシン向けの版 (macOS は `actions-runner-osx-arm64-*.tar.gz` 等、Windows は `actions-runner-win-x64-*.zip`) を、絶対パスのフォルダに展開してある。パスには空白と `` " ' ` $ ; & | < > % ^ `` を含められない (macOS では `\` も含められない)。`config.sh` / `config.cmd` は実行しない
  - macOS: ジョブが使うツール (Xcode 等) を入れてある。ジョブはディスパッチャと同じ PATH と環境変数を受け継ぐ
  - Windows: PowerShell (Windows PowerShell 5.1 で動く) と、ジョブが使うツールを入れてある。手順は [Windows 機で host プールを動かす](#windows-機で-host-プールを動かす) を参照

## 使い方

```bash
cp config.example.toml config.toml
# config.toml を編集する
./dispatch.py
```

`./dispatch.py --config <path>` で別の設定ファイルを使える。`uv` が無い場合は `python3 dispatch.py` で起動する。

設定の項目は [config.example.toml](config.example.toml) を参照。

起動後はログがリアルタイム表示される:

```text
[2026-01-01 00:00:00 UTC] Watching owner/repo every 15s
[2026-01-01 00:00:10 UTC] [windows-repo-1a2b3c] Started for owner/repo (pool windows)
[2026-01-01 00:00:20 UTC] [windows-repo-1a2b3c] 2026-01-01 00:00:20Z: Running job: build
[2026-01-01 00:03:00 UTC] [windows-repo-1a2b3c] 2026-01-01 00:03:00Z: Job build completed with result: Succeeded
[2026-01-01 00:03:05 UTC] [windows-repo-1a2b3c] Exited (code 0)
```

**Ctrl+C** で新しい runner の起動を止め、ジョブを待っている runner を止める。ジョブを実行中の runner は終わるまで待つ。
もう一度 **Ctrl+C** を押すと、実行中の runner も止める。

## ワークフロー側の設定

```yaml
jobs:
  build:
    runs-on: [self-hosted, linux, ephemeral]
  release:
    runs-on: [self-hosted, windows]
  ios:
    runs-on: [self-hosted, macOS]
```

`docker` プールと `host` プールの runner には、ディスパッチャが動いているマシンのアーキテクチャのラベル (`X64` / `ARM64`) が自動で付く。
`windows` プールのラベルは設定に書いたものだけが付く。

## macOS で常駐させる (launchd)

`launchd/install.sh` は、ディスパッチャをログイン中のユーザーの LaunchAgent (`local.github-runner-spawner`) として登録する。
ログイン時に起動し、プロセスが終わると launchd が 30 秒以内に起動し直す。
GUI でログインしているユーザーの LaunchAgent なので、keychain に保存した `gh` の認証を使える。

```bash
# gh auth token が動くシェルで実行する (PATH と GH_CONFIG_DIR をこのシェルから plist に書く)
launchd/install.sh            # config.toml を使う
launchd/install.sh other.toml # 別の設定ファイルを使う
launchd/uninstall.sh          # 登録を解除する
```

- ログ: `~/Library/Logs/github-runner-spawner/dispatch.log` (自動では切り詰めない)
- plist: `~/Library/LaunchAgents/local.github-runner-spawner.plist`。PATH には、`uv`・`gh`・`docker` のあるフォルダと `/opt/homebrew/bin`・`/etc/profiles/per-user/<user>/bin` 等の存在するものを入れる。`host` プールのジョブもこの PATH で動く
- ログイン直後に Docker がまだ起動していないと、ディスパッチャはエラーで終わり、launchd が起動し直す

ターミナルで動いているディスパッチャから切り替えるときは、二重に起動しないよう次の順に行う。
同じ設定ファイルを使う 2 つ目のディスパッチャはロックで起動を拒むが、別の設定ファイルや別のマシンのディスパッチャは止められない。

1. ターミナルのディスパッチャに Ctrl+C を 1 回送る
2. 実行中のジョブが終わり、`Stopped.` が出るのを待つ
3. `launchd/install.sh` を実行する
4. ログに `Watching ...` が出ることを確かめる

launchd がディスパッチャに SIGTERM を送ったとき (`launchd/uninstall.sh`・ログアウト・`kill <pid>`) の動き:

- 1 回目の Ctrl+C と同じく、新しい runner を起動しなくなり、ジョブを待っている runner を止める。実行中のジョブは最後まで走らせ、runner がすべて終わると `Stopped.` を出して終了する
- launchd は SIGTERM から 3600 秒 (plist の `ExitTimeOut`) たっても終わらなければ SIGKILL を送る。macOS の終了処理や再起動では、これより早く強制終了されることがある
- SIGKILL で終わったときは、実行中のジョブの runner (コンテナ・プロセス) が残る。次にディスパッチャが起動したときに、それらを止めて作業フォルダを消す。そのジョブは失敗になる
- `kill <pid>` で終わったときは、登録が残っているので launchd がすぐに起動し直す。止めたままにするときは `launchd/uninstall.sh` を使う

## Windows 機で host プールを動かす

Windows 機自身がディスパッチャを動かし、自分のジョブを受け持つ手順。ssh で接続する `windows` プールと違い、ジョブはログオン中のデスクトップのセッションで動く。

1. [uv](https://docs.astral.sh/uv/) (または Python 3.11 以上)・Git・[GitHub CLI](https://cli.github.com/) を入れ、`gh auth login` で認証する

   ```powershell
   winget install --id astral-sh.uv
   winget install --id Git.Git
   winget install --id GitHub.cli
   gh auth login
   ```

2. この repo を clone し、actions/runner の Windows 版を `C:\actions-runner` 等に展開する (`config.cmd` は実行しない)
3. `config.toml` に `host` プールを書く。`runner_dir` は `'C:\actions-runner'` のように Windows の絶対パスで書く
4. PowerShell で `uv run --script dispatch.py` を実行し、`Watching ...` が出ることを確かめる。止めるときは Ctrl+C を押す
5. ログオン時に自動で起動するよう、タスク スケジューラに登録する

   ```powershell
   $repo = "$env:USERPROFILE\github-runner-spawner"
   $action = New-ScheduledTaskAction -Execute (Get-Command uv).Source `
       -Argument "run --script `"$repo\dispatch.py`"" -WorkingDirectory $repo
   $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
   # 既定の実行時間の上限 (72 時間) と、バッテリー駆動のときに起動しない・止める既定を外す
   $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
       -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
   Register-ScheduledTask -TaskName github-runner-spawner -Action $action -Trigger $trigger -Settings $settings
   ```

ログオンするとディスパッチャのコンソールのウィンドウが開き、ログが表示される。
このウィンドウで Ctrl+C を押すと、ターミナルで動かしたときと同じく実行中のジョブを最後まで走らせてから止まる。
ウィンドウを閉じると、実行中のジョブも止まる。

## Docker イメージ

`docker` プールは起動時と 1 時間ごとに最新の runner のバージョンを調べ、`gh-runner-jit:<version>` をビルドする。
コンテナには repo ごとの named volume (npm cache・Playwright のブラウザ・hook test の slot) をマウントする。

## 補助スクリプト

- `cleanup-runners.sh` - GitHub に残った offline ランナーの削除と、`--volumes` で cache volume の削除

## テスト

```bash
python3 -m unittest
uvx ruff check . && uvx ruff format --check .
```
