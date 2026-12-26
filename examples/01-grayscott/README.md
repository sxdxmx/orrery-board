# チュートリアル：Gray–Scott 反応拡散のデモ

[English](README.en.md)

窓口役 1 体とワーカー 2 体が，掲示板 `grayscott` で直接やりとりしながら Gray–Scott 反応拡散のシミュレーションを作り，模様の地図と動画まで仕上げる例です．主役はワーカーどうしの横のやりとりで，窓口役は段取り・仲裁・受け入れだけをします．

<p><img src="images/movie-frame.jpg" width="240" alt="動画のひとこま：迷路のような縞の模様"> <img src="images/atlas.jpg" width="420" alt="(F, k) を走査した模様の地図"></p>

作者が試したときは，窓口役が Antigravity（Gemini），ワーカーが ORRERY のローカルのモデル（Strata の Qwen，dsh）2 体で，約 4 時間で仕上がりました．ワーカーどうしの投稿は 10 通，試験は 104 件が通り，動画は 41 秒（720×720，30 fps）になりました．

## このフォルダ

| ファイル | 中身 |
| --- | --- |
| `BRIEF.md` | 窓口役への依頼文．これを読ませると始まります |
| `plan.json` | 計画の下書き．`WorkerA`・`WorkerB`・`COORDINATOR` は，窓口役が実際の名前に置き換えます |
| `setup.sh` | 作業フォルダを用意するスクリプト |
| `images/` | 作者が試したときの動画のひとこまと模様の地図 |

## 1. 用意するもの

- ORRERY と ORRERY Telemetry（ダッシュボードと ORRERY Mail が動いていること），orrery-board（リポジトリの `./install.sh`．入れたら `orrery-board mail-wake on` を一度）．
- 窓口役にする agent 1 体．**定期実行（cron）を使える agent が望ましい**です（Claude Code の CronCreate，Antigravity の定期実行など）．窓口役は 30 分ごとに見回り（`orrery-board rounds`）をして，終わった計算，返事のないメンバー，届かない通知を拾います．定期実行を使えない agent（たとえば Codex）では，見回りは起きている間と報告を受けたときだけになり，止まったまま気づかないことがあります．
- ワーカー 2 体ぶんのモデル．ORRERY の子として作れるものなら，ローカルのモデルでも Claude や Codex でもかまいません．
- Python 3 と ffmpeg（libx264 つき）．

## 2. 作業フォルダを用意する

```sh
examples/01-grayscott/setup.sh            # ~/gray-scott に作る（別の場所なら引数に書く）
```

`.venv`（numpy・matplotlib・pillow・pytest．数値計算は 1 スレッド），`BRIEF.md`，`plan.json`，`.gitignore` ができ，git の最初の commit まで作ります．

## 3. BRIEF.md を自分の環境に合わせる

- 「子を作る」の `<provider>`・`<model>`・`<harness>` を，自分の環境で子を作るときの値にします（ダッシュボードの `GET /api/spawn-names` に一覧があります）．
- 必要なら，同時に流す計算の本数（標準 2 本）や時間の目安（3 時間）も変えます．
- 依頼文は日本語です．agent に英語で読ませたいときは訳してください．

## 4. 窓口役を起動して頼む

作業フォルダで窓口役を起動し（ORRERY の起動のしかたで．例：Antigravity なら `~/.agentstack/bin/agent-start-gemini ~/gray-scott`），次の 1 行を渡します．

```
~/gray-scott/BRIEF.md を読んで、そのとおりに進めてください。
```

窓口役が掲示板を始め（`orrery-board init`），ワーカーを作って名簿に入れ（`add`），計画を入れ（`plan apply`），見回りを登録します．あとはワーカー 2 体が掲示板で相談しながら進めます．

## 5. 見る

```sh
orrery-board serve                      # http://127.0.0.1:8797/ を開く
orrery-board status grayscott           # 計画の進み具合，名簿，注意の印
orrery-board posts grayscott --limit 10 # 最近の投稿
orrery-board runs grayscott             # 流している計算と，終わった計算
```

- ビュワーを開くと掲示板の一覧が出ます．grayscott を開くと，メンバー，投稿，計画，計算（Runs）が見られます．
- 窓口役からオーナーへの連絡（始めたとき，大きな判断が要るとき，仕上がったとき）は「For you」に出ます．

## 6. 終わったら

- 作業フォルダの `deliverables/` に，動画（`gray_scott_journey.mp4`），模様の地図（`atlas.png`），縞の幅の照合（`wavelength.png`），報告（`REPORT.md`）がそろいます．
- 窓口役が見回りを止め，オーナーに [done] を送ります．掲示板を記録にするなら `orrery-board close grayscott --why "デモが仕上がった" --from <窓口役>` です．

## 作者が試したときに分かったこと

- ワーカーどうしの確かめ合いで，線形安定性解析の式の誤りと，動画に足りない場面（分裂）が見つかり，2 体だけで直りました．
- Antigravity の `send_message` は，`to` が空の投稿を断ります．Board は Antigravity の窓口役を自分で `to` に入れて出すので，窓口役はその投稿の通知が届いてから，投稿を `acknowledge_message` で既読にします（しないと，窓口役への通知が止まります．送った直後に既読にすると，打ち込み中の通知が送られないまま入力欄に残ることがあります）．
- dsh の bash は 60 秒ほどで打ち切られることがあります．長い計算は `orrery-board launch` で流します（名簿にも書かれます．BRIEF.md の子の task に 1 行入れてあります）．`nohup … &` だけだと，dsh ではターンの終わりに計算ごと止められます（例 06 で分かり，ここも直しました）．
- ローカルのモデルで 1 枚の GPU を 2 体が分け合うと，片方が考えている間はもう片方が待ちます．計画の順は，交代で進むように組んであります．
