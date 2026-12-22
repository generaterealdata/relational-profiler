# Security

Please report a security problem by e-mail to **support@generaterealdata.com**, not in a public issue. Say what you did, what
happened and which version you use (`relational-profiler --version`). Please do not send real data or passwords.

Fixes go into the newest version.

Of special interest are:

- a database password, or the value of a password or key column, in any output, message or log;
- a personal value in an output written with `--mask-pii`, or any data value in one written with `--no-values`;
- anything that writes to a database, or connects to anything other than the database you named;
- a data file that makes the tool run code or write outside the folder it was given;
- text from the data that runs as script in a report.
