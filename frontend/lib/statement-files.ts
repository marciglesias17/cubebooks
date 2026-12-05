// Bank statement formats the importer takes, shared by every file picker that
// feeds it so they cannot drift apart.

/**
 * `accept` of the statement pickers. Extensions alone are not enough on iOS:
 * the Files app greys out a .csv unless its MIME type is listed too, and
 * depending on where the file comes from it is reported as either of the two
 * CSV types.
 */
export const STATEMENT_ACCEPT = [
  ".csv",
  ".xls",
  ".xlsx",
  "text/csv",
  "text/comma-separated-values",
  "application/vnd.ms-excel",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
].join(",");

/** File-name check applied after picking (drag and drop ignores `accept`). */
export const STATEMENT_EXTENSIONS = /\.(csv|xls|xlsx)$/i;
