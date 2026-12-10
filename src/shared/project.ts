/** Where FRIDAY is published. Updates are fetched only from this repository's GitHub Releases. */
export const REPO = 'AnalaAbhishek/Jarvis'
export const REPO_URL = `https://github.com/${REPO}`

/** Public half of the update-signing key. Every update manifest must carry a valid Ed25519 signature made with the private half,
 *  which exists only on the maintainer's Mac: someone who takes over the GitHub account still cannot push code to users. */
export const UPDATE_PUBLIC_KEY = `-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEARgCU60dekwmGq0KlTRp9cXVTq4EEdUh6ybmKMMc+8/o=
-----END PUBLIC KEY-----
`
