import { DataRelayLoginFlow } from '@datarelay-labs/foundation';
import { errorText } from './api';
import { authAdapter } from './foundation.config';
import type { User } from './types';

/** How Grant introduces itself before anyone is signed in. */
export const GRANT_IDENTITY = {
  productName: 'DataRelay Grant',
  productSubtitle: 'Approval Control Platform',
  description: 'Request. Approve. Execute. Sensitive actions wait for the explicit decision of a person.',
};

/** The shared DataRelay sign-in with Grant's own words, sessions and second factor. */
export function GrantLogin({ onAuthenticated }: { onAuthenticated: () => void }) {
  return (
    <DataRelayLoginFlow<User>
      {...GRANT_IDENTITY}
      adapter={authAdapter}
      onAuthenticated={onAuthenticated}
      mapError={(error) => ({ category: 'failed', message: errorText(error) })}
    />
  );
}
