"""Helpers for building SCB PxWeb queries."""

from __future__ import annotations

from dataclasses import dataclass, field

from expo_jbm329.services.rest.models import RestRequestConfig


class ScbQueryError(ValueError):
    """Raised when an SCB query cannot be built."""


@dataclass(frozen=True)
class ScbSelection:
    """A single SCB variable selection.

    Values retain their order and leading zeros when encoded as GET query
    parameters or a POST selection body.
    """

    variable: str
    values: tuple[str, ...] = field(default_factory=tuple)
    codelist: str | None = None

    def __post_init__(self) -> None:
        """Normalize and validate the selection data during dataclass initialization."""
        variable_name = str(self.variable).strip()
        if not variable_name:
            msg = "SCB variable name must not be empty"
            raise ScbQueryError(msg)

        cleaned_values = tuple(str(value).strip() for value in self.values if str(value).strip())
        if not cleaned_values:
            msg_0 = f"SCB selection for '{variable_name}' requires at least one selected values entry"
            raise ScbQueryError(msg_0)

        object.__setattr__(self, "variable", variable_name)
        object.__setattr__(self, "values", cleaned_values)


class ScbQueryBuilder:
    """Build valid SCB PxWeb GET parameters and POST requests for table downloads."""

    MAX_SELECTED_CELLS = 10_000

    def build(
        self,
        *,
        table_id: str,
        selections: list[ScbSelection] | tuple[ScbSelection, ...],
        lang: str = "sv",
    ) -> dict[str, str]:
        """Build SCB GET query parameters from a table id and selected values.

        Args:
            table_id: SCB table id such as "TAB6471".
            selections: Variable choices to include in the query.
            lang: Language code such as "sv" or "en".

        Returns:
            Dictionary of query parameters suitable for httpx or requests.

        Raises:
            ScbQueryError: If the parameters are invalid.
        """
        self.table_url(table_id)
        self._validate_selections(selections)

        params: dict[str, str] = {
            "lang": str(lang).strip() or "sv",
        }

        for selection in selections:
            name = str(selection.variable).strip()
            params[f"valueCodes[{name}]"] = ",".join(selection.values)
            if selection.codelist:
                params[f"codelist[{name}]"] = str(selection.codelist).strip()

        return params

    def build_post_request(
        self,
        *,
        name: str,
        table_id: str,
        selections: list[ScbSelection] | tuple[ScbSelection, ...],
        lang: str = "sv",
    ) -> RestRequestConfig:
        """Build an SCB POST request with selected values in its JSON body.

        Args:
            name: Nonempty name for the REST request.
            table_id: SCB table id such as "TAB6471".
            selections: Variable choices to include in the request body.
            lang: Language code such as "sv" or "en".

        Returns:
            Validated request configuration for the existing REST client.

        Raises:
            ScbQueryError: If the table id or selections are invalid.
            ValueError: If the request name is empty.
        """
        url = self.table_url(table_id)
        self._validate_selections(selections)

        body_selections: list[dict[str, object]] = []
        for selection in selections:
            entry: dict[str, object] = {
                "variableCode": selection.variable,
                "valueCodes": list(selection.values),
            }
            if selection.codelist:
                entry["codelist"] = str(selection.codelist).strip()
            body_selections.append(entry)

        request = RestRequestConfig(
            name=name.strip(),
            url=url,
            method="POST",
            query_params={"lang": str(lang).strip() or "sv"},
            json_body={"selection": body_selections},
        )
        request.validate()
        return request

    def _validate_selections(self, selections: list[ScbSelection] | tuple[ScbSelection, ...]) -> None:
        """Validate variable uniqueness and the selected-cell limit for either method."""
        if not selections:
            msg = "At least one SCB selection is required"
            raise ScbQueryError(msg)

        seen: set[str] = set()
        selected_cells = 1
        for selection in selections:
            name = str(selection.variable).strip()
            if not name:
                msg = "SCB selection variable name must not be empty"
                raise ScbQueryError(msg)
            if name in seen:
                msg_0 = f"Duplicate SCB selection for '{name}'"
                raise ScbQueryError(msg_0)
            seen.add(name)

            selected_cells *= len(selection.values)

        if selected_cells > self.MAX_SELECTED_CELLS:
            msg_0 = (
                "SCB query exceeds the maximum allowed number of selected cells "
                f"({selected_cells} > {self.MAX_SELECTED_CELLS}). Reduce the selections "
                "or split the query into smaller parts."
            )
            raise ScbQueryError(msg_0)

    @staticmethod
    def table_url(table_id: str) -> str:
        """Return the SCB table data endpoint for a table id."""
        cleaned_table_id = str(table_id).strip()
        if not cleaned_table_id:
            msg = "SCB table id must not be empty"
            raise ScbQueryError(msg)
        return f"https://statistikdatabasen.scb.se/api/v2/tables/{cleaned_table_id}/data"
