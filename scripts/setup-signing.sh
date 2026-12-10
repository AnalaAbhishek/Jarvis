#!/bin/zsh
# One-time: create the "JARVIS Local Signing" certificate so every rebuild of JARVIS.app has the same identity and macOS keeps
# its permissions (Accessibility, Microphone, Camera, Speech, Automation). Safe to run again: it does nothing if already set up.
#
# The certificate is self-signed and only meaningful on this Mac. It lives in its own keychain
# (~/Library/Keychains/jarvis-signing.keychain-db), locked with a random password that is stored in your login keychain,
# so signing never needs your own password and never shows a prompt.
set -euo pipefail
KC="$HOME/Library/Keychains/jarvis-signing.keychain-db"
NAME="JARVIS Local Signing"

if [[ -f "$KC" ]] && security find-identity -p codesigning "$KC" 2>/dev/null | grep -q "\"$NAME\""; then
  echo "Already set up: $(security find-identity -p codesigning "$KC" | grep "$NAME" | awk '{print $2}')"
  exit 0
fi

PW=$(/usr/bin/openssl rand -hex 24)
[[ -f "$KC" ]] || security create-keychain -p "$PW" "$KC"
security set-keychain-settings -lut 300 "$KC"
security add-generic-password -U -s "JARVIS signing keychain" -a jarvis -w "$PW" -T /usr/bin/security "$HOME/Library/Keychains/login.keychain-db"

D=$(mktemp -d); chmod 700 "$D"
trap 'rm -rf "$D"' EXIT
cat > "$D/c.conf" <<EOF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $NAME
O = JARVIS (this Mac only)
[ext]
basicConstraints = critical, CA:false
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
subjectKeyIdentifier = hash
EOF
/usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -keyout "$D/k.pem" -out "$D/c.pem" -config "$D/c.conf" 2>/dev/null
P12=$(/usr/bin/openssl rand -hex 16)
/usr/bin/openssl pkcs12 -export -inkey "$D/k.pem" -in "$D/c.pem" -name "$NAME" -out "$D/i.p12" -passout "pass:$P12" 2>/dev/null
security unlock-keychain -p "$PW" "$KC"
security import "$D/i.p12" -k "$KC" -P "$P12" -T /usr/bin/codesign >/dev/null
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$PW" "$KC" >/dev/null

# codesign only finds identities in keychains on the search list: add ours after the existing ones.
current=(${(f)"$(security list-keychains -d user | tr -d '"' | sed 's/^ *//')"})
[[ " ${current[*]} " == *" $KC "* ]] || security list-keychains -d user -s "${current[@]}" "$KC"

echo "Created: $(security find-identity -p codesigning "$KC" | grep "$NAME" | awk '{print $2}') \"$NAME\""
echo "Rebuild with: npm run package   (then grant JARVIS's permissions one last time)"
