# Clean values

Clean a column's text, replace a value, fill missing entries or convert a
column's data type. These operations change the dataset in the active result
tab. Review the result after each change.

Select a **ready result tab**, then right-click the column header. The
available actions depend on the column's type and contents.

## Clean text {#clean-text}

Open **Cleanse data…** on the column-header menu. Its actions include:

| Action | What it does |
|---|---|
| **Trim (remove whitespace)** | Removes whitespace at the start and end of each value. |
| **Normalize whitespace** | Replaces runs of whitespace with one space and trims the ends. |
| **Convert to lowercase**, **Convert to uppercase**, **Convert to title case**, **Capitalize first letter** | Changes the letter case of text values. |
| **Replace text…** | Replaces matching text in the column. |
| **Insert text…** | Inserts text into values at a chosen position. |
| **Remove text (simple)…** | Removes a literal text match. |
| **Remove text (regex)…** | Removes text matching a regular expression. |
| **Keep digits only**, **Keep letters only** | Removes characters that are not digits or letters. |

For example, trimming `"  North  "` gives `"North"`. Normalizing
`"North   Region"` gives `"North Region"`. These are text-cleaning operations;
they are not numeric or date conversions.

These actions are also available for supported columns containing both numbers
and text. Cleaning converts the entire selected column to text; it does not
clean only the cells that were text already. For example, **Keep digits only**
turns `-1.5` into `15` because it removes both the minus sign and decimal point.
Review the result before converting the column to a numeric type.

## Replace Excel errors with missing values {#excel-errors}

Excel error cells such as `#N/A`, `#DIV/0!` or `#VALUE!` load as their error
text, so they remain visible in the table. Empty Excel cells load as missing
values and are shown blank. Expo Studio does not discard error values
automatically.

To turn error values into missing values:

1. Right-click the column header and open **Cleanse data…**.
2. Select **Replace Excel errors with missing…**.
3. Choose **All error values** or a single error value. Each choice shows the
   number of cells it affects.

Only cells whose entire value exactly matches the chosen error text are
changed; for example, `#n/a` or `#N/A text` are kept. Other values, the
column's data type and all rows stay unchanged. If the column contains no
error values, a message says so and nothing changes. Because a loaded error
value is text, a cell that literally contains the text `#N/A` is treated the
same way.

For example, a column containing `0.25`, `#N/A` and `1` becomes `0.25`, a
missing value and `1`, and can then be converted with
**Convert to float (Float64)**.

## Replace a value from a cell {#replace-value}

To replace a value using a cell as the starting point:

1. Right-click the cell containing the value.
2. Open **Value…** and select **Replace value…**.
3. Enter the new value. Leave **Replace all** unchecked to change only the
   selected cell; check it to replace exact matches throughout that column.
4. Confirm the change.

This cell-menu action uses the selected cell's value as the match. It is not a
substring or regular-expression replacement. The replacement is entered as
text, and the column is converted to text for this operation.

## Fill missing values {#fill-missing}

Right-click a column header and open **Fill missing values…**. The numeric
**Mean**, **Median** and **Mode** actions are available for numeric columns;
**Custom value…** lets you enter a value appropriate to the column's type.
These actions fill missing entries only. If the column has no missing values,
there is nothing to fill.

For example, if a numeric **Amount** column contains `10`, a missing value and
`30`, both its mean and median are `20`. Filling with either replaces the
missing entry with `20`; the existing values stay unchanged. **Mode** uses the
most frequent value.

An empty text value such as `""` is not the same as a missing value. Filling
missing values does not replace empty text.

## Convert a data type {#data-types}

Automatic datatype inference when loading a dataset is separate from these
explicit conversions. Supported loaders use nullable integers and booleans
when missing values require them; this does not fill the missing cells.
Complete inferred columns normally retain native storage, while typed files
can preserve explicitly nullable columns even without missing values.
See the source-specific rules for [local files](../get-data/local-files.md),
[SQL results](../get-data/sql-queries.md#result-datatypes) and
[REST responses](../get-data/rest-api.md#result-datatypes).

Right-click a column header, open **Datatype…**, then choose an available
conversion:

| Conversion | Notes |
|---|---|
| **Convert to category…** | Store repeated labels as categories; see [Work with categories](#categories) for conversion options and maintenance. |
| **Convert to text (string)** | Treats values as text. |
| **Convert to integer (Int64)** or **Convert to float (Float64)** | Converts numeric-looking values to a numeric type. |
| **Convert to datetime…** or **Convert to date…** | Choose an input format or auto-detection. Date drops the time; datetime keeps it. Numeric values are not treated as dates. |
| **Convert to boolean…** | Specify which text values mean True and which mean False. Matching ignores letter case; trim surrounding whitespace first if needed. |

Integer and float conversions reject nonblank values that cannot be represented
safely. Clean those values first, then convert; a failed conversion leaves the
dataset unchanged. Empty and whitespace-only text becomes missing, while
existing missing cells remain missing. For example, remove `"-"` from a mixed
column containing `0.25`, `"-"` and `1` before converting it to float. The
result keeps all three rows as `0.25`, missing and `1.0`. A stored Excel value
of `0.25` remains `0.25` even when the workbook displays it with percentage
formatting. Numeric values, including proportions, are not inferred as dates;
date-like text and Excel cells already loaded as dates remain eligible. Date and
boolean conversions retain their existing handling of unparseable values. The
menu only enables conversions supported for the selected column.

## Work with categories {#categories}

A categorical column stores values as labels from a defined list of categories.
For example, a **Priority** column might contain `Low`, `Medium` and `High`.
The category list is separate from the rows: a category can remain in the list
even when no current row uses it.

Category order, row order and column order are different. Setting category
order does not rearrange rows or move the column. Use **Sort ascending** or
**Sort descending** afterward to sort rows by the category list, or
[Order](organize-columns.md#change-column-order) to move the column.

### Convert a column to category {#convert-to-category}

In **Convert to categories**, select **Help** at the bottom left or press
**F1** to open this section. **OK** and **Cancel** remain on the right.
Help preserves the selected options and does not convert the column.
If the browser cannot be opened, a warning includes the manual URL.

1. Right-click the column header and select **Datatype… → Convert to category…**.
2. Choose a **Category order** and review the checkboxes described below.
3. Select **OK** to convert the column.

The action is offered for eligible text-like columns with repeated values.
It is disabled if the column is already categorical or does not meet the
conversion requirements. Missing entries remain missing, not a category named
`Missing`.

The order options arrange the category list, not the rows:

| Category order | Meaning |
|---|---|
| **Alphabetically** | Sort labels alphabetically. This is the default. |
| **By frequency** | Put the most frequent label first, followed by less frequent labels. |
| **Preserve existing order** | Use the order in which distinct values first appear in the current dataset. |

For example, with values `Medium`, `Low`, `High`, `High`, `High`, `Low`:

| Choice | Category list |
|---|---|
| Alphabetically | High, Low, Medium |
| By frequency | High, Low, Medium |
| Preserve existing order | Medium, Low, High |

**Categories should be ordered** declares that the categories have a meaningful
ranking. Leave it unchecked for labels such as regions; check it for levels
such as priority, then set the intended order explicitly. It is unchecked by
default. Even an unordered categorical column has a category list used when
sorting rows; checking this option does not itself sort the table.

**Strict mode (unknown values → NA)** is checked by default. It describes
converting values outside the category list to missing values. In this
conversion dialog, however, the list is built from all current nonmissing
values. Checking or unchecking strict mode therefore produces the same result
for those values. It is not a rule that validates future edits.

### Rename a category {#rename-category}

1. Right-click the categorical column header and select
   **Datatype… → Rename category…**.
2. Choose the existing label under **Category**.
3. Enter a nonempty **New name**, then select **OK**.

This changes every occurrence of the chosen label in that column, not the
column's name or just one cell. For example, rename `Medium` to `Normal` to
update all Medium priorities.

Renaming to a label that already exists **merges the categories**. Renaming
`Medium` to `High`, for example, leaves both sets of rows labelled `High`.
After a merge, review the category order and set it again if needed.

### Set category order {#set-category-order}

In **Order categories**, select **Help** at the bottom left or press **F1**
to open this section. **OK** and **Cancel** remain on the right. Help preserves
your category sequence and options without applying them. If the browser
cannot be opened, a warning includes the manual URL.

To rank priorities as **Low → Medium → High** rather than alphabetically:

1. Right-click the categorical column header and select
   **Datatype… → Set category order…**.
2. Drag the labels into the desired sequence, or select a label and use
   **Up** and **Down**.
3. Leave **Ordered category** checked to declare a meaningful ranking.
4. Select **OK**. To rearrange the rows too, use **Sort ascending** afterward.

**Sort alphabetically** rearranges the dialog's list.
**Restore original order** restores the list as it was when you opened the
dialog, not necessarily its order when the dataset was first loaded.

| Option | Meaning |
|---|---|
| **Ordered category** | Marks the list as a meaningful ranking. It is checked by default when this dialog opens. |
| **Strict mode (unknown values → NA)** | Converts any value outside the listed categories to missing. It is unchecked by default. |
| **Add missing values last** | With strict mode off, appends observed labels absent from the list, in first-appearance order. It is checked by default. |

Despite its label, **Add missing values last** refers to missing *category
labels*, not missing cells: it neither fills missing entries nor moves them.
It has no effect when strict mode is on. With strict mode off and this option
also off, values outside the list still become missing.

The dialog starts with the complete existing category list and lets you
reorder it, not add or delete labels. Normally, therefore, the strict and
append options do not change any values.

### Remove unused categories {#remove-unused-categories}

After filtering rows, a category may remain defined even though no remaining
row uses it. Right-click the categorical column header and select
**Datatype… → Remove unused categories** to drop these unused labels.

For example, if the category list is `Low`, `Medium`, `High` but the remaining
rows contain only `Low` and `High`, the list becomes `Low`, `High`. This action
does not remove rows, change populated cells or fill missing values. Unlike
**Rename category…** and **Set category order…**, it runs without a configuration
dialog.

## Review or undo a change

Use **Undo** on the toolbar to reverse a recent operation when an undo step is
available. To save the prepared dataset, select its result tab and export it;
see [Export a dataset](../export-and-report/export-data.md).
