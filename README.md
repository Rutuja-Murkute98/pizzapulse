# PizzaPulse

PizzaPulse lets store managers explore pizza sales through a natural-language chat interface.
It translates questions into validated, read-only SQL and restricts results to the manager's stores.

Tested in demo mode with synthetic data. Not deployed.

## Tech stack

Python, Flask, LangGraph, PostgreSQL, SQLGlot, pytest and Docker.

## Results

<table>
  <tr>
    <td align="center">
      <a href="docs/assets/orders-demo.png"><img src="docs/assets/orders-thumb.png" width="260" alt="Synthetic pizza count question and result"></a><br>
      Pizza count
    </td>
    <td align="center">
      <a href="docs/assets/pizzas-demo.png"><img src="docs/assets/pizzas-thumb.png" width="260" alt="Synthetic top-five pizza chart"></a><br>
      Top pizzas
    </td>
    <td align="center">
      <a href="docs/assets/sql-demo.png"><img src="docs/assets/sql-thumb.png" width="260" alt="SQL for the synthetic pizza count"></a><br>
      SQL inspection
    </td>
  </tr>
</table>

*Demo mode · synthetic data. Click a screenshot to view it at full size.*
