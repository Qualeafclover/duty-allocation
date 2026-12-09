#!/usr/bin/env bash
# origin/main の新しいコミットが、今のブランチに入っているかを確かめて、入っていなければ知らせる。
# Claude Code を起動したとき（.claude/settings.json）と、ブランチを切り替えたとき（.githooks/post-checkout）に動く。
# 知らせるだけで、作業は止めない

cd "$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0

# ネットワークがないときに待たされないよう、10 秒であきらめる
if ! timeout 10 git fetch --quiet origin main 2>/dev/null; then
    echo "origin から最新の main を取得できませんでした（オフラインかもしれません）。あとで git fetch origin を実行してください。"
    exit 0
fi

branch="$(git branch --show-current)"
behind="$(git rev-list --count HEAD..origin/main 2>/dev/null)" || exit 0
[[ "$behind" -gt 0 ]] || exit 0

if [[ "$branch" == "main" ]]; then
    cat <<MSG
注意: main ブランチが origin/main より ${behind} コミット古くなっています。
作業を始める前に、git pull で最新にしてください。
MSG
else
    cat <<MSG
注意: ブランチ ${branch:-（ブランチなし）} に、origin/main の新しいコミットが ${behind} 個入っていません。
- これから新しい作業を始めるなら、最新の main からブランチを作ってください: make branch NAME=<ブランチ名>
- このブランチで作業を続けるなら、先に git merge origin/main で取り込んでください（競合したら、チームの経験者に相談してください）。
MSG
fi
