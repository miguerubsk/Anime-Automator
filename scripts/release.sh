#!/usr/bin/env bash
# Lanzamientos: una versión por commit de master, con la imagen de Docker,
# su SHA-512 y la firma GPG. Lo usa el flujo de GitHub Actions
# (.github/workflows/release.yml); también se puede lanzar en local.
#
#   scripts/release.sh version [commit]          vAAAA.MM.DD.N del commit (N: el n.º de ese día)
#   scripts/release.sh notes   [commit]          notas del lanzamiento (el mensaje del commit)
#   scripts/release.sh build   <commit> <dir>    imagen <nombre>-<versión>.tar.gz y SHA512SUMS en <dir>
#   scripts/release.sh sign    <dir>             SHA512SUMS.asc (GPG_KEY, GPG_PASSPHRASE opcionales)
#   scripts/release.sh publish <commit> <dir> [--latest]
#                                                crea el lanzamiento en GitHub con lo que haya en <dir>
#   scripts/release.sh history [--publish]       los commits de master que aún no tienen lanzamiento;
#                                                con --publish los construye, firma y publica
#
# La versión sale solo de la fecha del commit (hora de Madrid) y de cuántos
# commits de master hay ese día hasta él, así que en GitHub y en local da lo
# mismo. Nada se publica dos veces: si el lanzamiento ya existe, se salta.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
export TZ=Europe/Madrid

name() {
    local repo="${GITHUB_REPOSITORY:-$(git remote get-url origin)}"
    repo="${repo##*/}"
    repo="${repo%.git}"
    echo "${repo,,}"
}

version() {
    local commit day n
    commit="$(git rev-parse "${1:-HEAD}")"
    day="$(git log -1 --format=%cd --date=format-local:%Y.%m.%d "$commit")"
    n="$(git log --first-parent --format=%cd --date=format-local:%Y.%m.%d "$commit" | grep -cx "$day")"
    echo "v$day.$n"
}

notes() {
    local commit="${1:-HEAD}"
    # el cuerpo del commit sin las líneas de coautoría y de sesión
    git log -1 --format=%b "$commit" | grep -vE '^(Co-Authored-By|Claude-Session|Signed-off-by):' || true
    cat <<EOF

---
Commit: $(git rev-parse "$commit")

Imagen: \`docker load < $(name)-$(version "$commit").tar.gz\`
Comprobar: \`gpg --verify SHA512SUMS.asc SHA512SUMS && sha512sum -c SHA512SUMS\`
EOF
}

build() {
    local commit="$1" dir="$2" ver tag file
    ver="$(version "$commit")"
    tag="$(name):${ver#v}"
    file="$(name)-$ver.tar.gz"
    mkdir -p "$dir"
    # el contexto es el árbol del commit tal cual (solo lo que está en git)
    git archive --format=tar "$commit" | docker build -q -t "$tag" - >/dev/null
    docker save "$tag" | gzip -9 > "$dir/$file"
    (cd "$dir" && sha512sum "$file" > SHA512SUMS)
    echo "$tag"
}

sign() {
    local dir="$1" args=(--batch --yes --armor --detach-sign)
    [ -n "${GPG_KEY:-}" ] && args+=(--local-user "$GPG_KEY")
    if [ -n "${GPG_PASSPHRASE:-}" ]; then
        args+=(--pinentry-mode loopback --passphrase-fd 0)
        printf '%s' "$GPG_PASSPHRASE" | gpg "${args[@]}" -o "$dir/SHA512SUMS.asc" "$dir/SHA512SUMS"
    else
        gpg "${args[@]}" -o "$dir/SHA512SUMS.asc" "$dir/SHA512SUMS"
    fi
}

published() {
    gh release view "$1" >/dev/null 2>&1
}

publish() {
    local commit="$1" dir="$2" latest="${3:-}" ver subject
    commit="$(git rev-parse "$commit")"
    ver="$(version "$commit")"
    if published "$ver"; then
        echo "$ver ya está publicado: no se toca"
        return 0
    fi
    [ -f "$dir/SHA512SUMS.asc" ] || { echo "falta la firma en $dir (scripts/release.sh sign $dir)" >&2; return 1; }
    subject="$(git log -1 --format=%s "$commit")"
    gh release create "$ver" "$dir"/* --target "$commit" --title "$ver · $subject" \
        --notes "$(notes "$commit")" --latest="$([ "$latest" = --latest ] && echo true || echo false)"
}

history() {
    local mode="${1:-}" commit ver dir tag failed=() newest=""
    for commit in $(git rev-list --reverse --first-parent HEAD); do
        ver="$(version "$commit")"
        newest="$ver"
        if published "$ver"; then
            echo "= $ver ${commit:0:7} ya publicado"
            continue
        fi
        echo "+ $ver ${commit:0:7} $(git log -1 --format=%s "$commit")"
        [ "$mode" = --publish ] || continue
        dir="$(mktemp -d)"
        if tag="$(build "$commit" "$dir")" && sign "$dir" && publish "$commit" "$dir"; then
            docker rmi -f "$tag" >/dev/null 2>&1 || true
        else
            failed+=("$ver ${commit:0:7}")
        fi
        rm -rf "$dir"
    done
    if [ "$mode" != --publish ]; then
        echo "(solo la lista: con --publish se construyen, firman y publican los marcados con +)"
        return 0
    fi
    # el más reciente queda como «latest»
    [ -n "$newest" ] && published "$newest" && gh release edit "$newest" --latest >/dev/null
    if [ ${#failed[@]} -gt 0 ]; then
        printf 'No se pudieron publicar:\n' >&2
        printf '  %s\n' "${failed[@]}" >&2
        return 1
    fi
}

cmd="${1:-}"
shift || true
case "$cmd" in
    version|notes|build|sign|publish|history) "$cmd" "$@" ;;
    *) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
