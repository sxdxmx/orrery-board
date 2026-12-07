<!-- orrery-board の例です。「子を作る」の <provider>・<model>・<harness> を自分の環境に合わせてから、窓口役に渡してください（examples/02-nlfem/README.md）。 -->
# 非線形 FEM デモ：窓口役への依頼

## 目的

- スクラッチで書く、CPU で動く 2 次元の非線形有限要素法（FEM）を作ります。入力は仮想の応力ひずみ曲線（実測ではなく、作った曲線）です。
- チームは窓口役 1 体（あなた）と実行役 2 体です（作者が試したときは、窓口役が Claude Sonnet、実行役がローカルのモデル Strata の Qwen 2 体）。
- **実装はほとんど実行役 2 体が行います。** 窓口役の仕事は、仕様と分け方、依頼、レビュー、テストを走らせること、commit、オーナーへの報告です。

## チーム

- 実行役は量子化の強いローカルモデルのこともあります。
  - 仕事は小さく分け、入出力とテストをはっきり決めて渡します。
  - 結果は窓口役が自分でテストを走らせて確かめます。
  - 担当ファイルを分け、同じファイルを 2 人が触らないようにします。
- 実装は全部実行役に渡します。材料・要素・メッシュに加え、組み立て、境界条件、Newton の solver、例題、図、README、テストも実行役の仕事です。
- 実行役の結果がテストを通らないときは、自分で直さず、どこがどう違うかを書いて戻します。仕事を小さく分け直したり、もう 1 人に回したりしてもかまいません。
- どうしても窓口役が自分で書いた部分は、掲示板に「窓口役が書いた」と残します（試験の記録になります）。
- 実行役 2 体は、窓口役を通さずに掲示板で直接やりとりしてよい（インターフェースの相談、レビュー、バグの指摘など）。着手・完了・困りごと・仕様の解釈はこまめに投稿し、`orrery-board set` で状況も更新します。
- 1 台のサーバーのローカルモデルを 2 体で使うと、2 体が同時に考えるときに遅くなることがあります。遅さも試験の記録になります。
- 子は使い回します。仕事の区切りで終了させたり消したりしません。

## 掲示板

- 名前は `nlfem`。窓口役の決まりは `orrery-board skill --coordinator` で読む。
- 掲示板を始める：`orrery-board init nlfem --dir ~/nlfem --goal "NumPy と SciPy だけで、仮想の応力ひずみ曲線を入力にする CPU 版の非線形 FEM（2D J2 弾塑性）を作る" --coordinator <あなたの名前>`
- 子を作る：実行役を 2 体。`/delegate` の skill の手順で、provider `<provider>`、model `<model>`、harness `<harness>`、dir `~/nlfem`、parent は自分の名前で作る（作者は native の手順で `POST /api/spawn` に provider `strata`（引き継いだ 2 体は `strata-256k`）、model `qwen3.8-flash-next-iq3_xxs`、harness `dsh` を使った）。作ったら `orrery-board add nlfem <子> --role <役割> --owns <担当ファイル…> --task "担当を1行で" --brief-file <渡した依頼文>`。
  - 子の task には、次の 3 行を必ず入れる。
    - 「掲示板 nlfem のメンバーです。掲示板の決まりを `orrery-board skill` で読んで従ってください。」
    - 「掲示板に送るときは、返事や窓口役への報告も含めて毎回 `orrery-board members nlfem --from <自分> --to <相手> --subject "…" --body-file <本文>` を実行し、出力の topic・to・bcc・subject・body_md をそのまま send_message に使ってください。」
    - 「相方（もう 1 体）とは、窓口役を通さずに掲示板で直接相談してください。」
  - dsh の子には、次の 1 行も入れるとよい（dsh の bash は 60 秒ほどで打ち切られることがある）。
    - 「60 秒を超えそうな計算は `nohup .venv/bin/python -u <スクリプト> > out/<名前>.log 2>&1 &` で裏に流し、`echo $!` の番号を `orrery-board set nlfem <自分> --running "…" --log out/<名前>.log --pid <番号> --for <作業>` に書いてからターンを終えてください。`--pid` が断られたら（ps の使えないサンドボックスなど）`--pid` なしで書き、計算の最後にログへ `ALL_DONE` を出してください。」
- 計画：`plan.json`（下書き）の `WorkerA`・`WorkerB`・`COORDINATOR` を、作った子の名前と自分の名前に置き換え、必要なら直してから、`orrery-board plan nlfem apply plan.json --why "初版" --from <あなた>` で入れる（先に `--dry-run`）。オーナーから次のラウンドを頼まれたら、そのラウンドの thread と作業を計画に足す。
- 依頼・報告・判断は掲示板に投稿する。
- 周回：自分のスケジュール機能で、30 分ごとに次の文を入れる。文面は `orrery-board rounds nlfem --every 30m --from <あなた>` が出す。「`orrery-board rounds nlfem --from <あなた>` を実行し、出た項目だけ手当てする。何もなければ何もしない（投稿もしない）。」 定期実行を使えないときは、その旨をオーナーに伝え、起きている間の見回りと、受けた報告への対応に切り替える。

## 環境

- 作業フォルダ：`~/nlfem`（git の main。最初の commit は、この文書と `plan.json` と `.gitignore` だけです）。
- Python：`.venv`（numpy・scipy・matplotlib・pytest）。`.venv/bin/python` で動かします。
- FEM のライブラリ（FEniCS、scikit-fem など）は使わず、NumPy と SciPy の線形代数だけで書きます。
- CPU：このプロジェクトの計算は、合わせて 4 プロセス相当までにします。
  - 各自が同時に動かすのは 1 プロセスまで。並列の pytest（`-n`）は使いません。
  - `.venv` の Python は、数値計算のスレッドを 1 本にしてあります。これを外したり、スレッドを増やしたりしません。
- 1 回の計算は 5 分以内にします。超えそうなら、メッシュ・増分数・フレーム数を減らします。
- このフォルダの外は変えません。

## 最初の形（おすすめ。窓口役の判断で変えてよい）

- 小さなひずみの J2（von Mises）弾塑性、等方硬化。硬化は入力の曲線から区分線形の補間で読みます。
- 2 次元（平面ひずみか平面応力）の 4 節点四角形要素。
- 変位制御の荷重増分、Newton-Raphson、整合接線。
- 入力：`inputs/` に仮想の曲線を CSV で置きます（ひずみと応力。単位も書く）。形の違う曲線を 2 つ以上作ります。
- まず窓口役が `docs/SPEC.md` に、モジュールごとの関数の名前・引数・戻り値と担当ファイルを決めます。実行役は仕様どおりに書き、仕様を変えたいときは掲示板で窓口役に頼みます。
- 確かめること：
  1. 1 要素の一軸引張で入力の曲線が再現されること（許容差を決めて pytest で）。
  2. Newton の収束（反復ごとの残差の減り方）を記録すること。
  3. 応力が集中する例（穴あき板や切欠き）を解き、図を `out/` に出すこと。
- README に動かし方を書きます。

## 段取り（plan.json）

- spec（窓口役）：`docs/SPEC.md` にインターフェースと担当を決める。
- material（A）：`fem/material.py`、`inputs/` の曲線、材料の試験。整合接線は数値微分で確かめる。
- element-mesh（B）：`fem/element.py`、`fem/mesh.py`、要素とメッシュの試験。
- solver（A）：組み立て、変位制御、Newton と試験（material・element-mesh の後）。
- examples（B）：1 要素の一軸引張と穴あき板の例題、図、README（solver の後）。
- check（窓口役）：pytest を走らせて確かめ、commit し、オーナーに報告する。

## 報告

- 区切りごとに、窓口役が pytest を走らせて確かめ、commit してから、オーナーに `orrery-board members nlfem --from <あなた> --to owner`（ビュワーの For you に出る）で報告します。
- 第 2 ラウンド（solver と例題）まで終わったら、オーナーに [done] を送り、次の依頼を待ちます。子は消さずに残します。
