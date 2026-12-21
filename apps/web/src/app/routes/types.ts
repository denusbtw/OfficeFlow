import type { ReactNode } from "react";
import type { MessageKey } from "../../i18n";
import type { Session } from "../session";

export interface AppRoute {
  path: string;
  element: ReactNode;
  /** Used for the document title. */
  title: MessageKey;
  /** Module id from the manifest (GET /modules). A route of a disabled module explains itself. */
  module?: string;
  /** Present only for implemented pages that belong in the sidebar. */
  nav?: { label: MessageKey; visible?: (s: Session) => boolean };
}
