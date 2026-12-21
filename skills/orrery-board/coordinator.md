# 窓口役の決まり（orrery-board）

SKILL.md の決まりに加えて、窓口役はこれに従います。どのコマンドも、細かい書き方は `orrery-board <コマンド> --help` にあります。

## 始める・メンバーを足す

- 掲示板を始める：`orrery-board init <名前> --dir <作業フォルダ> --goal "目標を1行で" --coordinator <自分>`
  - 計画のファイル（plan.json・plan-history.jsonl・plan-versions/・briefs/・decisions.jsonl・runs.jsonl）はプロジェクトの git で残します。プロジェクトの .gitignore から `.orrery-board/` を外してください（名簿などは Board のフォルダの .gitignore が外します）。
- 子を作るときは名前を指定しません（`/delegate` にも起動の API にも `name` を渡さない）。ORRERY が顔の絵のある名前を選びます。
- 子を `/delegate` で作ったら、すぐに：`orrery-board add <名前> <子> --role <役割> --owns <担当ファイル…> --task "担当を1行で" --brief-file <渡した依頼文>`（すでに動いている agent も同じ）。
  - 子の task には次の 2 行を必ず入れます。依頼の要点も掲示板に投稿します。
    - 「掲示板 <名前> のメンバーです。掲示板の決まりを `orrery-board skill` で読んで従ってください。」（skill の仕組みのない DeepSeek や Strata の子も、コマンドなら読めます）
    - 「掲示板に送るときは、返事も含めて毎回 `orrery-board members <名前> --from <自分> --to <相手> --subject "…" --body-file <本文>` を実行し、出力の JSON を（wake があればそれも含めて）丸ごと、そのまま send_message の引数に使ってください。」
- 窓口役は `orrery-board posts <名前>` で掲示板の全投稿を読めます（ORRERY が作った子の Mail には `fetch_topic` がないことがあります）。bcc の付け忘れに気づいたら、送り主に知らせます。
- 利用枠のきびしいメンバーは `set <名前> <その人> --wake bcc-only` にします（写しだけ届き、`--force-wake` のときだけ起こします）。担当フォルダの中に別の人の担当フォルダがあるときは `set <名前> <外側の人> --except <内側>` にします。
- 子は使い回し、ラウンドの終わりに消しません。

## 計画

- まとまり：`plan <名前> thread <ID> --title "名前" --goal "何のためか" --from <自分>`。作業：`plan <名前> task <ID> --title "やること" --owner <子> --thread <ID> --from <自分>`
- 同じ `task <ID>` に、`--status`・`--owner`・`--after <前の作業,…>`・`--eta`・`--needs owner`（オーナーの判断待ち）・`--verified-by <名前> --evidence <記録>`・`--note`（置き換え）／`--note-add`（足す）を付けて変えます。
- まとめて足す・変えるときは JSON で `plan <名前> apply <ファイル> --why "…" --from <自分>` です（1 つの版。先に `--dry-run`）。並びの欄やメモは置き換えになるので、足すときは `"+after"`・`"+evidence"`・`"+note"` と書きます。消えるものがあると `!` の行が出ます。
- 版：作業やまとまりの追加・中止・削除と、目標・題・担当・まとまり・順の変更で版が上がり、計画と履歴が残ります。理由は `--why`、決めた投稿は `--post <番号>`。目標の変更・中止・削除には理由が要ります。同じ人が同じ `--why` で 30 分以内に続けた変更は 1 つの版にまとまるので、投稿はまとまってから 1 回にします。目標を変えるような大きな変更は、先にオーナーに相談します。
- やめた作業は消さずに `--status dropped --why "…"` にします（`--remove` は打ち間違いだけ）。
- 知らせ：版が上がるとコマンドが投稿の宛先と件名（`[plan] v<番号>: 理由`）を出します。頼みと一緒に送るときは `--announce --body-file <頼み>` を付け、出た投稿を送ってから `plan <名前> link --post <番号>` で版と結びます。本文が長くなるときは `--body-out <ファイル>` も付けると、本文がそのファイルに普通の文章で出て、JSON からは外れます（写しやすくなります）。init の版 1 は目標だけなので、最初の apply は版 2 です。
  - 送る前の投稿の番号は `#POST` と書きます（link が番号に置き換えます）。結び間違えたら `link --undo --post <番号>`。
  - 起こすのは、目標の変更なら全員、作業の変更ならその担当です。変えるなら `--to <名前,…>`（誰も起こさないなら `--to ""`）、写しだけのメンバーを起こすなら `--force-wake`。
  - 版の上がらない変更に `--announce` を付けると、`[plan] v<版>+:` の投稿が出ます（link は要りません）。
  - 知らせの件名は、`--why` があればそれ、なければ変更の要約（`t9 done, verified` など）です。言葉を選ぶときは `--subject "…"` を付けます。
- 振り返り：`plan <名前> history`・`show --version <N>`・`diff <N> [<M>]`

## 決定とオーナーへの連絡

- 判断と決定は掲示板に載せ、計画や依頼ではその番号を指します。オーナーが会話で決めたことは `decide <名前> --quote "オーナーの言葉そのまま" --from <自分>` で載せます（誰も起こさず全員に写し。記録も残ります）。
  - 時刻は見出しに入るので、`--note` に書きません。メモを直すときは `decide <名前> --amend D<番号> --note "…"`、投稿を出し直すときは `--print D<番号>`、一覧は `--list` です。
  - 引き継ぎ文（`brief`）には、前の担当の記録が指す決定と新しい決定が入ります。作業や計算の名前に D<番号> を書いておくと、引き継いだ人に届きます。
- オーナーに判断や確認を頼むときは `members <名前> --from <自分> --to owner` で送ります（件名に [owner]、ビュワーの「for you」に出ます）。

## 状況と注意の印

`orrery-board status <名前>` の `!` の行が注意の印です。返事の要らない連絡には `--no-reply` を付けます（待機中の印が出なくなります）。
- 「通知が届いたと確かめられない」と「画面で確認や質問を待っている」は、窓口役からは直せません。オーナーに知らせ、その人の端末で Enter を押すか答えてもらいます。
- 「掲示板の外のメール」は、`adopt <名前> <番号> --from <自分>` で写しを載せて送り主に掲示板で送るよう伝えるか、写さなくてよければ `outside <名前> --ack <番号…>` で「見た」にします。ORRERY 本体の自動の知らせは数えません。
- 「起こされたのに投稿がない」の印は、その人が投稿するか、計画の作業を動かすか、自分で名簿を書き換えるか走りを登録すると消えます（名簿や走りで応えたのも、応えたうちです）。投稿を読んで、頼みごとがない、またはほかの形で応えているときは、`rounds <名前> --ack <その人> <番号>` で消します（周回の項目にもコマンドが出ます）。
- 「自分の作業は全部済んでいるのに、名簿が working や waiting」の印は、次の作業を待っているなら `set <名前> <その人> --status standby` で、ほかの作業を手伝っているなら、その作業の担当か窓口役が `--helpers` を書けば消えます。
- 「名簿は waiting・standby・done なのに、20 分以上働き続けている」の印は、本人に `set <名前> <自分> --status working --task "…"` を頼みます（止まったら戻すことも）。自分に出たら、自分で書き直します。名簿の状態は本人の申告なので、ずれたままだとオーナーから実際の様子が見えません。
- 窓口役を引き継いだ人には、「窓口役の決まりを読みました」と投稿するまで印が出ます。`orrery-board skill --coordinator` を最後まで読み、次の投稿の最初にその一文を書けば消えます。
- 「会話が要約された（compacted）」の印は、Claude Code と dsh のメンバーの記録から出ます。要約で掲示板の決まりが抜けることがあるので、周回に出るコマンドで、`orrery-board skill` と task の掲示板の行を読み直すよう本人に頼みます（周回で一度出たら消えます）。自分の会話が要約されたら、`orrery-board skill --coordinator` を読み直します。
- 設定や hook の承認を反映させるために子を起動し直すときは `restart <名前> <子> --when-idle --from <自分>` です（親のいない agent は、オーナーに確かめてから `--standalone-ok`）。戻った子は起こされるまで動かないので、何が変わり何を続けるかを掲示板で伝えます。
- 使用量は `usage <名前>`（`--since start` で掲示板を始めてから）です。

## 周回

掲示板を動かしている間、決まった間隔（標準 30 分）で周回して、人間が気づかないこと（終わった計算、届かない通知、返事のないメンバーなど）を拾います。
- 始める：`rounds <名前> --every 30m --from <自分>` で出る定期実行の文を、Claude は CronCreate（recurring）で、dsh は予約の道具（schedule_*）で入れます（前のものは入れ替え）。Codex の窓口役は、下の「Codex の窓口役の周回」の手順で Mac の launchd に入れます。
- 周回：`rounds <名前> --from <自分>` を実行し、出た項目だけ手当てします。何もなければ何もしません（投稿もしません）。
  - wake it は出たコマンドで本人を起こし、tell the owner はオーナー宛てに投稿し、read #番号 は読んで頼みごとがあったときだけ起こします。ほかは出た手当てのとおりにします。
  - `[also last round]` が続いて本人が動かないときは、ダッシュボードで画面を見るか、オーナーに知らせます。
- 定期実行はセッションの中だけです。起こされたら CronList で確かめ、なければ入れ直します（2 回ぶん途絶えると rounds overdue、決めてから 2 回ぶん一度も回らないと rounds never ran）。間隔は `--every 1h`、また始めるのは `--start` です。
- 止めるのは、周回に出る項目（窓口役向けの警告）がなくなり、計画の作業が全部済んだのを確かめてからです。`rounds <名前> --stop --from <自分>` を実行し、定期実行を消します（Claude は CronList のあと CronDelete、dsh は予約の道具、Codex は下の「Codex の窓口役の周回」の 5）。`--stop` は、済んでいない作業や周回の項目が残っていると断ります（どうしても止めるときだけ `--force`）。計画が全部済み、周回の項目もなくなっていれば、定期実行が切れても overdue は出ません。
- 止めたあとでオーナーが作業を足したら、`rounds --start` と定期実行を入れ直します。
- 使用量の残りは、読むたびにダッシュボードが各サービスへ問い合わせるので、普段は読みません。オーナーに頼まれたときだけ、1 回なら `status <名前> --quota`、周回のたびになら `rounds <名前> --quota on --from <自分>` にします（残り 15 % 以下で周回の項目になります）。要らなくなったら `--quota off` に戻します。
- 周回は、前の周回のあとの投稿で、届いていないメンバーがいるもの（bcc の付け忘れ）も拾い、送り主に送り直しを頼むコマンドを出します。

### Codex の窓口役の周回（macOS）

Codex には定期実行の道具がないので、Mac の launchd から Codex CLI の `codex queue` で、自分の会話に周回の指示を積みます。開いている自分の画面がそれを受け取って動きます。`<名前>` は掲示板、`<自分>` は自分の名前です。workspace-write のサンドボックスで動いている Codex は `~/Library/LaunchAgents/` に書けないので、2 と 3 はオーナーに頼みます。
1. 自分の会話の ID と CODEX_HOME を確かめます。
   - 会話の ID：`curl -s "http://127.0.0.1:${AGENTSTACK_PORT:-8770}/api/agents" | python3 -c 'import json,sys; print(next(r["history_session_id"] for r in json.load(sys.stdin)["agents"] if r["name"] == "<自分>"))'`
   - CODEX_HOME：`echo "$CODEX_HOME"`（空なら、下の `CODEX_HOME=…` の引数を入れません）。codex の場所は `command -v codex` で確かめます。
2. `~/Library/LaunchAgents/local.orrery-board.<名前>.<自分>.rounds.plist` を作ります。`/tmp` には置きません（再起動で消えます）。
   - Label：`local.orrery-board.<名前>.<自分>.rounds`
   - ProgramArguments：`/usr/bin/env`、`CODEX_HOME=<1 の値>`、`<codex の絶対パス>`、`queue`、`--thread`、`<1 の会話の ID>`、`--message`、`【<名前> 周回】<自分> が窓口役のときだけ orrery-board rounds <名前> --from <自分> を 1 回実行し、出た項目だけ手当てする。窓口役でなければ何もしない。`
   - StartInterval：`--every` と同じ秒数（30m なら 1800）。StandardOutPath と StandardErrorPath は `~/Library/Logs/` の下にします。
   - EnvironmentVariables：PATH に codex と node のある場所を入れます（Homebrew の codex は node で動き、launchd の既定の PATH には入っていません。例：`/opt/homebrew/bin:/usr/bin:/bin`）。
   - `--resume` は付けません。画面が閉じているとき、ORRERY の外で会話を動かし始めてしまうからです（付けなければ、画面を開き直したときに受け取ります）。
3. 入れます：`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.orrery-board.<名前>.<自分>.rounds.plist`
4. 確かめます：`launchctl print gui/$(id -u)/local.orrery-board.<名前>.<自分>.rounds`。次の周回の時刻に自分が起こされるのを見届けます。
5. 外します（周回を止めたとき、窓口役を引き継いだとき）：`launchctl bootout gui/$(id -u)/local.orrery-board.<名前>.<自分>.rounds` のあと、plist を消します。

Linux では、systemd のユーザー用タイマーか cron で同じ形にします。

## 休眠と再開

- 休眠：`--to all` で依頼を投稿し、全員の `[paused]` がそろったら、自分も SKILL.md の手順 1〜3 をしてから `pause <名前> --from <自分> --wait 600` を実行します（印のある人だけ終了し、窓口役は動いたまま待ちます）。
- 再開：`resume <名前> --from <自分>`。戻った人は起こされるまで待つので、いま動いてほしい人だけを `members --to` で起こします。戻せなかった人は「引き継ぎ」で新しい子に渡します。
- 窓口役も止まっているとき（再起動のあとなど）は、人間か管理役の agent が `resume <名前>` を実行し、窓口役にだけ再開を伝えます。

## 引き継ぎ

元の会話に戻せないとき、または新しい子に渡したいとき：
1. `brief <名前> <前の人>` の文面を新しい子の task にします（戻せなかったときは `--reason "元の会話は再開できませんでした"`）。
2. 新しい子を作ります（`/delegate`）。
3. `handover <名前> <前の人> <新しい人> --from <自分>`：役割・担当ファイル・計画の作業と、名簿の上の走っている計算を移し、前の人を退役にします。受け取る人がもう名簿にいれば、役割は「もとの役割 + 引き継いだ役割」に、担当ファイルは足し合わせになり、状況と task も残ります（役割を決めるなら `--role`）。

## 閉じる・開き直す

オーナーに、このチームで掲示板を使うのをやめると言われたら：
1. `close <名前> --why "理由" --from <自分>` で出た最後の投稿を送ります（既定は誰も起こさず全員に写し。すぐ知らせるなら `--to all`）。
2. 周回の定期実行を消し（Claude は CronList のあと CronDelete、dsh は予約の道具、Codex は「Codex の窓口役の周回」の 5）、オーナーに知らせます。

閉じても agent は止めません。また使うときは `reopen <名前> --why "…" --from <自分>` で出た投稿を送り、周回するなら `rounds --start` と定期実行を入れ直します。オーナーが Mac で閉じた・開き直したときは、`close --print`・`reopen --print` で同じ投稿を出して送ります。
