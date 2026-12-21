import type { MessageKey } from "../en";
import { common } from "./common";
import { events } from "./events";
import { booking } from "./booking";
import { food } from "./food";
import { finance } from "./finance";
import { core } from "./core";
import { ai } from "./ai";
import { mini } from "./mini";
import { enums } from "./enums";
import { errors } from "./errors";

export const domains = { common, events, booking, food, finance, core, ai, mini, enums, errors };

export const uk: Record<MessageKey, string> = {
  ...common,
  ...events,
  ...booking,
  ...food,
  ...finance,
  ...core,
  ...ai,
  ...mini,
  ...enums,
  ...errors,
};
