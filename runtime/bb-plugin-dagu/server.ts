import type { BbPluginApi } from '@get-bb/plugin-sdk';
import { portSchema } from './connection.mjs';

export default function plugin(bb: BbPluginApi) {
  bb.settings.define({
    port: {
      type: 'number',
      label: 'Local Dagu web port',
      default: 8080,
      experimental_schema: portSchema,
    },
  });
}
