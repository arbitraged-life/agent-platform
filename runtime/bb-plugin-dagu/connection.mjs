// @ts-check

/** @param {unknown} value */
function validatePort(value) {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 1 || value > 65535) {
    return { issues: [{ message: 'Use an integer TCP port from 1 to 65535.' }] };
  }
  return { value };
}

export const portSchema = {
  '~standard': {
    version: /** @type {const} */ (1),
    vendor: 'bb-plugin-dagu',
    validate: validatePort,
  },
};

/** @param {unknown} port */
export function localDaguUrl(port) {
  const result = validatePort(port);
  if (result.issues) throw new Error(result.issues[0].message);
  return `http://127.0.0.1:${result.value}/`;
}
