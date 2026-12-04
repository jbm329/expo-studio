# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/).

## [1.6.0] - 2026-12-04

### Added
- Inspect database table and view properties from the schema browser
- Load database schemas asynchronously to keep the workbench responsive
- Optionally open an associated SQL editor tab when connecting to a database
- Enable console logging in packaged builds when troubleshooting

### Changed
- SCB query builder sends requests with POST to avoid URL length limits
- Join status columns identify their source datasets and join type without overwriting existing columns

### Fixed
- Keep database connection state synchronized across the workbench and prevent unintended reconnections
- Handle password-protected Excel workbooks gracefully
- Safely handle mixed numeric and text columns
- Support joins between NumPy `int64` and pandas nullable `Int64` keys
- Keep SQL identifier highlighting consistent after disconnecting
- Allow wrapped lint feedback in the derived-column dialog

## [1.5.0] - 2026-11-12

### Added
- Context-sensitive Help and F1 links to user manual sections in settings, data operations, and Advanced Analysis
- Remove duplicate rows from result tabs, or exclude duplicates when concatenating datasets
- Select columns and specify typed defaults for absent columns when concatenating datasets
- Specify typed defaults for unmatched rows when joining datasets

### Changed
- Preserve nullable integer and boolean types when loading supported file, SQL, ODBC, and REST datasets and when joining or concatenating datasets
- Format result-tab numbers according to their data type and system locale
- Join status columns identify the source datasets and join type, with unique names that preserve existing columns

### Fixed
- Preserve integer results in supported derived-column expressions
- Preserve nullable integer precision when sorting and retain missing rows in not-equals filters

## [1.4.0] - 2026-11-06

### Added
- Online user manual with task-based guides for the workbench, data sources, data preparation and transformation, analysis, exports, and reports
- Help menu link to open the user manual

### Technical
- Documentation build and preview commands, with validated and guarded publication for stable releases

## [1.3.0] - 2026-11-03

### Added
- Derived columns now support typed conditional expressions, including text-only datasets
- Datetime grouping functions for derived columns, including localized full and abbreviated month names
- Multiline derived-column formula editor with column autocomplete and inline syntax diagnostics
- Choose where to insert a derived column, or create one directly to the right of a column from its header menu
- Reorder dataset columns with undo support while preserving column metadata and formatting
- Reshape metrics now include median and ordered FIRST/LAST values

### Changed
- SQL autocomplete recognizes quoted identifiers and inserts names using the active database dialect's quoting rules
- Valid handwritten reshape metric conditions can now be opened and edited in the visual condition builder
- Updated fg-data-profiling to 4.20.0 and Pillow to 13.0.0.0

## [1.2.0] - 2026-10-28

### Added
- DuckDB datasource support for existing local files in read-only mode
- Reshape datasets by dimensions with named SUM, AVG, MIN, MAX, COUNT, and COUNT DISTINCT metrics, optional per-metric conditions with a visual builder, syntax linting and column autocomplete, a five-row preview, and asynchronous result-tab creation with cancellation

### Fixed
- The cancel-process toolbar action now updates its translation when the language changes

## [1.1.0] - 2026-10-21

### Changed
- Result tabs now support Close, Close others, Close all to the right, and Close all, with reliable bulk closing and pending-job cleanup
- Improved Advanced Analysis layouts with consistent settings summaries, result sections, and scrolling
- Charts adapt to long labels, keeping text readable in the app, Excel exports, and HTML reports
- Advanced Analysis stays bound to the selected dataset, with its name and dimensions shown in the window title

### Added
- Standardized localization and added support for German, French, Spanish, Italian and Polish languages
- MySQL/MariaDB support via bundled PyMySQL and MySQL Connector/Python drivers, and PostgreSQL support via bundled psycopg, in addition to ODBC connectivity; tested on Linux (Fedora 44), with Windows support not yet tested
- Categorical tab in Statistics with frequency counts, percentages, and separate missing-value counts
- Continuous mean/SD and median/quartile summaries with Shapiro-Wilk reporting guidance
- Dataset Overview with dimensions, missingness, duplicates, column profiles, warnings, and first/last 10-row previews and exports (separate Excel sheets or grouped CSV/binary rows, retaining overlap)
- Shapiro-Wilk normality tests and distribution charts for numeric columns
- Welch's t-test for two-group comparisons, with group-level normality checks
- Student's t-test as an equal-variance alternative for two-group comparisons
- Mann-Whitney U test as a nonparametric two-group comparison
- One-way ANOVA for parametric comparisons across three or more groups
- Kruskal-Wallis test as a nonparametric multi-group comparison
- Pearson chi-square test with expected counts and adjusted residuals
- Fisher's exact test guidance and results for applicable 2x2 tables
- Wilcoxon signed-rank test for two repeated measurements
- Friedman test and Kendall's W for three or more repeated measurements, with distribution and subject-trajectory charts
- Pearson, Spearman, and Kendall tau-b correlation matrices with confidence intervals, significance tests, and Holm adjustment
- Multiple linear regression with numeric and categorical predictors, confidence intervals, summaries, and diagnostics
- Logistic regression for binary outcomes with odds ratios, ROC/AUC, and calibration diagnostics
- Poisson regression for count outcomes with rate ratios and dispersion diagnostics
- Negative Binomial regression for overdispersed counts with rate ratios and confidence intervals
- Cox proportional-hazards regression with hazard ratios, forest plots, and Kaplan-Meier survival curves
- Univariate outlier screening using IQR, z-score, and modified z-score methods
- Multivariate outlier detection using Isolation Forest and Local Outlier Factor
- K-means, DBSCAN, and agglomerative clustering with cluster summaries and PCA projections
- PCA with optional standardization, explained variance, feature loadings, and score plots
- Time-series preparation with optional resampling, autocorrelation, and additive or multiplicative seasonal decomposition
- Time-series export and report presentation for applied settings, including automatic-period intent and unavailable diagnostics without implying that decomposition was calculated
- Export for all nine analyses: applied-result tables and available charts in Excel; one table per CSV or binary export
- Session report drafts for all nine analyses with selected components, notes, metadata, ordering, and asynchronous in-app HTML preview
- Correlation report entries show their applied method and ordered columns; different methods coexist while column changes and rerun captures can be explicitly replaced or updated
- Self-contained HTML report saving with background generation, safe replacement, and automatic opening in the default browser
- Consistent Analysis configuration pane widths, adaptive layouts, and scrolling

## [1.0.0] - 2026-10-06

### Added
- SQL editor with syntax highlighting, autocomplete, and linting
- Data import from files and databases
- REST API data loading
- Join and concat operations
- Pandas DataFrame support
- Derived columns
- Dataset overview analysis
- Descriptive statistics
- Distribution analysis
- Normality testing (Shapiro-Wilk)
- Group comparison and hypothesis testing
- Chi-square tests
- Correlation explorer
- Linear regression
- Univariate and multivariate outlier analysis

### Technical
- Async job framework
- Pending result tabs
- Internationalization (i18n)
- GitHub Actions CI/CD
- Cross-platform packaging
