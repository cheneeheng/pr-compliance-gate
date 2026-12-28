# Customer export

The export runs every night at 02:30, except on Sundays, on 1 January and on 25 and 26 December.

1. It reads all customers and turns each into one row.
2. It leaves out a customer with an empty field, and lists the reason.
3. It sends the rows to the partner portal in batches of 200.
4. It shows a summary in the back office, with the most frequent reasons first.

A request that fails for a short time is sent again, three times in all. If the portal still does not
answer, the export stops, and the next night starts from the beginning.
