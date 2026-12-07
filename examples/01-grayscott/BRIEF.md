<!-- orrery-board の例です。「子を作る」の <provider>・<model>・<harness> を自分の環境に合わせてから、案内役に渡してください（examples/01-grayscott/README.md）。 -->
# 反応拡散（Gray–Scott）デモ：案内役への依頼

## 目的

ワーカー 2 体（作者が試したときは、ローカルのモデル Strata の Qwen 2 体）が、掲示板で互いに直接やりとりしながら Gray–Scott 反応拡散のシミュレーションを作り、最後に動画まで仕上げます。主役はワーカーどうしの横のやりとりです（群れ、swarm のように）。案内役のあなたは、目標と段取りを出し、決まらないことの仲裁と、最後の受け入れだけをします。

## 成果物（作業フォルダ `~/gray-scott`）

1. `deliverables/gray_scott_journey.mp4`：30〜45 秒、1080×1080 以下、30 fps、H.264。(F, k) を模様の領域を渡り歩くように少しずつ変え、斑点・縞・迷路・分裂（mitosis）などの移り変わりを見せる。画面の隅に、いまの F, k と模様の名前を出す。
2. `deliverables/atlas.png`：(F, k) を格子状に走査した模様の地図。各マスに、最終状態の V の小さな画像を並べる。
3. `deliverables/wavelength.png` と `deliverables/REPORT.md`：縞の幅を FFT で測った値と、線形安定性解析で予想した幅を、数値つきで比べる。REPORT.md には、作り方、確かめたこと、試験の結果、誰が何をしたか、ワーカーどうしの投稿の数を短く書く。
4. コード：`gs/`（Python のパッケージ）と `tests/`（pytest）。Python は `.venv/bin/python`（numpy・matplotlib・pillow・pytest が入っている）。動画は ffmpeg（libx264 つき。Homebrew なら `/opt/homebrew/bin/ffmpeg`）で書き出す。

## 決まり

- 掲示板の名前は `grayscott`。案内役の決まりは `orrery-board skill --coordinator` で読む。
- 掲示板を始める：`orrery-board init grayscott --dir ~/gray-scott --goal "Gray–Scott 反応拡散を実装し、模様の地図・理論との照合・動画まで仕上げる" --coordinator <あなたの名前>`
- 子を作る：ワーカーを 2 体。`/delegate` の skill の手順で、provider `<provider>`、model `<model>`、harness `<harness>`、dir `~/gray-scott`、parent は自分の名前で作る（作者は native の手順で `POST /api/spawn` に provider `strata-256k`、model `qwen3.8-flash-next-iq3_xxs`、harness `dsh` を使った）。作ったら `orrery-board add grayscott <子> --role <役割> --owns <担当ファイル…> --task "担当を1行で" --brief-file <渡した依頼文>`。
  - 子の task には、次の 3 行を必ず入れる。
    - 「掲示板 grayscott のメンバーです。掲示板の決まりを `orrery-board skill` で読んで従ってください。」
    - 「掲示板に送るときは、返事も含めて毎回 `orrery-board members grayscott --from <自分> --to <相手> --subject "…" --body-file <本文>` を実行し、出力の topic・to・bcc・subject・body_md をそのまま send_message に使ってください。」
    - 「相方（もう 1 体）とは、案内役を通さずに掲示板で直接相談してください。案内役に送るのは、2 人で決まらないことと、仕上がりの報告だけです。」
  - dsh の子には、次の 1 行も入れるとよい（dsh の bash は 60 秒ほどで打ち切られることがある）。
    - 「60 秒を超えそうな計算は `nohup .venv/bin/python -u <スクリプト> > out/<名前>.log 2>&1 &` で裏に流し、`echo $!` の番号を `orrery-board set grayscott <自分> --running "…" --log out/<名前>.log --pid <番号> --for <作業>` に書いてからターンを終えてください。」
- 計画：`plan.json` の `WorkerA`・`WorkerB`・`COORDINATOR` を、作った子の名前と自分の名前に置き換えてから、`orrery-board plan grayscott apply plan.json --why "初版" --from <あなた>` で入れる（先に `--dry-run`）。
- CPU：このマシンでは、計算を同時に 2 本まで（1 本 1 コア。`.venv` は数値計算を 1 スレッドに抑えてある）。長い計算は裏で流し、`orrery-board set grayscott <自分> --running "…" --log <ログ> --pid <番号> --for <作業>` を書く。
- ローカルのモデルで 1 枚の GPU を 2 体が分け合うときは、片方が計算を流している間に、もう片方が書く、というように交代する（計画の順もそうなっている）。
- 周回：自分のスケジュール機能（Antigravity なら定期実行）で、30 分ごとに次の文を入れる。文面は `orrery-board rounds grayscott --every 30m --from <あなた>` が出す。「`orrery-board rounds grayscott --from <あなた>` を実行し、出た項目だけ手当てする。何もなければ何もしない（投稿もしない）。」 仕上がったら消す。定期実行を使えないときは、その旨をオーナーに伝え、起きている間の見回りと、受けた報告への対応に切り替える。
- オーナーへの連絡は `orrery-board members grayscott --from <あなた> --to owner`（ビュワーの For you に出る）で、始めたとき、大きな判断が要るとき、仕上がったときだけ。
- 時間の目安は 3 時間。

## 段取り（plan.json）

- interface（2 体で）：出力の形式を決める（npz の中身、(F, k) の格子、フレームの間隔）。
- solver（A）：数値解法（周期境界、安定条件 dt ≤ dx²/(4·max(Du, Dv)) の確かめつき）と試験。
- atlas（A）：(F, k) の走査と模様の地図。
- theory（B）：線形安定性解析による縞の幅の予想と、FFT での測り方。
- movie（B）：動画の (F, k) の道筋を決めて書き出す。
- review-a（B が A のものを）：solver と試験を確かめる。
- review-b（A が B のものを）：theory と動画を確かめる。
- report（案内役）：成果物をそろえ、REPORT.md を書き、オーナーへ [done]。

## 受け入れ

- 試験がすべて通る。動画が再生でき、長さと大きさが上のとおり。地図に斑点・縞・迷路が見える。FFT と理論の差が REPORT.md に数値で書いてある。
- 最後に `orrery-board posts grayscott --json` から、ワーカーどうしの投稿の数と、案内役が送った・受けた投稿の数を数えて、REPORT.md と [done] に書く。
- 終わったら、周回の定期実行を消し、オーナーに [done]（`--to owner`）を送る。子は消さずに残す。
