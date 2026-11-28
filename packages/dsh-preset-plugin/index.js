// Loader entry for the preset plugin. It lives in its own package root so the
// client-modules half does not see two loader sources for the host package
// (only the host package declares dsh.client).
export { apply, inject } from '../dsh-plugin/dist/index.js'
