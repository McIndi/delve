# Searching, Filtering and More

Delve provides a comprehensive search interface that supports a wide range of search commands and the ability to define custom search commands. These commands are categorized into four types: Data Sources, Queryset Transformations, Generic Transformations, and Visualization Commands.

## Data Sources
Data source commands are used to pull data into your results. These commands retrieve data from various sources and integrate it into the Delve platform.

### Example Commands

- `search`: Retrieve data through Delve, including the models of registered apps.
- `request`: Perform an HTTP request and return the data. It needs the `events.use_request_command` permission, and only reaches public addresses unless an admin allows more (see the admin Configuration page).
- `read_file`: Retrieve data from an uploaded file.

## Queryset Transformations
Queryset transformation commands act on Django Querysets (such as the output of the `search` command) and expose Queryset methods. These commands allow you to directly affect the SQL statements before they are executed, resulting in faster performance.

### Example Commands

- `qs_filter`: Filter the queryset based on specified criteria.
- `qs_explain`: Explain the queryset execution plan.
- `qs_latest`: Retrieve the latest entry in the queryset.
- `qs_first`: Retrieve the first entry in the queryset.
- `qs_earliest`: Retrieve the earliest entry in the queryset.
- `qs_count`: Count the number of entries in the queryset.

## Generic Transformations

Generic transformation commands modify data from a source command in some way.
While Queryset Transformations accept and return Django `QuerySet` objects,
Generic Transformations are designed to accept and return arbitrary Python data
structures (`int`, `str`, `list`, `dict`, `tuple`, etc.). A list of dictionaries
representing rows is a common pattern. These commands are versatile and work
well with diverse sets of data, although they may be slower than their `qs_`
counterparts.

### Example Commands

- `rename`: Rename fields in the result set.
- `replace`: Replace values in the result set.
- `rex`: Extract fields using regular expressions.
- `dedup`: Remove duplicate entries from the result set.
- `sort`: Sort the result set based on specified criteria.

`select` and `filter` can walk nested fields with double-underscore paths
(eg. `extracted_fields__auth__display_name`), which is useful when different
sourcetypes populate `extracted_fields` with different shapes. A path segment
that's missing on a given event resolves to `None` rather than raising an
error, and a `filter` predicate (`icontains`, `startswith`, etc.) that can't
be evaluated against `None` is treated as not matching, instead of aborting
the whole search - the same way a database `NULL` behaves for most lookups.

## Visualization Commands
Visualization commands take a result set and generate a table, chart, or other visualization. These commands help you to display your data in a meaningful and interactive way.

### Example Commands

- `chart`: Generate a chart based on the result set.
- `table`: Generate a table based on the result set.

## Queryset Grouping
The `qs_group_by` command allows you to group records from a QuerySet based on specified fields and expressions. This command is useful for aggregating data and performing calculations on grouped records.

### Example Commands

- `qs_group_by`: Group records based on specified fields and expressions.

### Example Usage
Here are some example commands to use the `qs_group_by` functionality:

```bash
# Group records by a single field and calculate the average of another field
search index=test | qs_group_by extracted_fields__foo avg_bar=Avg(Cast(extracted_fields__bar,IntegerField))

# Group records by multiple fields and count the number of records in each group
search index=test | qs_group_by extracted_fields__foo extracted_fields__bar count=Count('id')

# Group records by a field and filter the groups based on an aggregate condition
search index=test | qs_group_by extracted_fields__foo avg_bar=Avg(Cast(extracted_fields__bar,IntegerField)) | qs_having avg_bar__gt=1

# Filiter records, select nested fields and calculate the difference in days between the created field (index timestamp) and the timestamp field (timestamp from the text of the event)
search
| qs_values created event_host=KT(extracted_fields__host) timestamp=KT(extracted_fields__timestamp) message=KT(extracted_fields__msg)
| qs_annotate index_delay=ExpressionWrapper((F(created)-Cast(timestamp,DateTimeField))/60/60/24,output_field=DurationField)
```

> **Note:** these expressions have no spaces inside the parentheses on purpose - see
> [Quoting Multi-Word Arguments](#quoting-multi-word-arguments) below for why.

### Explanation

- `qs_group_by extracted_fields__foo avg_bar=Avg(Cast(extracted_fields__bar,IntegerField))`: Groups records by the `extracted_fields__foo` field and calculates the average of the `extracted_fields__bar` field, casting it to an integer.
- `qs_group_by extracted_fields__foo extracted_fields__bar count=Count('id')`: Groups records by the `extracted_fields__foo` and `extracted_fields__bar` fields and counts the number of records in each group.
- `qs_group_by extracted_fields__foo avg_bar=Avg(Cast(extracted_fields__bar,IntegerField)) | qs_having avg_bar__gt=1`: Groups records by the `extracted_fields__foo` field, calculates the average of the `extracted_fields__bar` field, and filters the groups to include only those with an average greater than 1.

The `qs_group_by` command is a powerful tool for aggregating and analyzing data within Delve, allowing you to perform complex queries and calculations on grouped records.

## Difference between Events and events

When talking about Queries in Delve, we can distinguish between `Event` instances, which are `Event`s stored in the database, and 'events' as the unit of data passed between search commands within the context of a Query execution.

Let's take a look at an example:

```bash
search --last-15-minutes index=default
| select extracted_fields
| explode extracted_fields
```

In this example, we start with the same result set that was produced with the previous query, but now the results of the `search` search command have been passed to the `select` search command.

The `select` search command is used to select which fields from the events to keep. The result of this `select` will be that all fields other than `extracted_fields` will be dropped.

The `explode` search command is used to take a field that contains key-value pairs and expand that object to several fields, one for each key-value pair at the top.

So, as you can see, the 'events' passed between the search commands can contain fields other than those of the `Event` instances.

## Example Usage
Here are some example commands to use the search functionality:

```bash
# Basic search to retrieve data from the Delve database  
search --index default text__icontains="error"

# Perform an HTTP request and return the data
request GET https://api.example.com/data
# (needs the "Can use the request search command" permission)

# Retrieve data from an uploaded file
read_file example.xml

# Filter the queryset based on specified criteria
qs_filter field1=value1

# Rename a field in the result set
rename --from-field old_field --to-field new_field

# Generate a bar chart with specified X and Y fields
chart --type bar --x-field date --y-field count
```

## Using Pipe Characters to Create Pipelines
Delve allows you to chain multiple search commands together using the pipe character `|`. This creates a pipeline where the output of one command is passed as input to the next command. For example:

```bash
search --index default text__icontains="error" | rename --from-field old_field --to-field new_field | chart --type bar --x-field date --y-field count
```

In this example, the `search` command retrieves data, the `rename` command renames a field, and the `chart` command generates a bar chart based on the result set.

## Jinja2 Templating
Delve supports Jinja2 templating for search commands. This allows you to dynamically generate search commands based on context variables. The context is built by merging the user's GlobalContext and the LocalContext included in the request. For example:

```bash
search --index {{ index }} text__icontains="{{ keyword }}"
```

In this example, `{{ index }}` and `{{ keyword }}` are Jinja2 template variables that will be replaced with their corresponding values from the context.

Search-command templates run in a Jinja2 sandbox. Context variables, filters,
and control blocks remain available, but access to Python internals such as
`__class__` and `__globals__` is restricted. Direct interpolation of a missing
variable still renders an empty string; the `default` filter can supply a
fallback. To use a filter in a query,
escape its pipe as `||`, for example `echo "{{ keyword||upper }}"`.

A sandbox violation that raises `SecurityError` stops the pipeline before the
offending command or any later command executes. The resolve API reports it in
its existing `[{"exception": "SecurityError: ..."}]` response with HTTP 200;
direct saved-query execution propagates the exception. Earlier commands are not rolled
back. Some direct accesses to restricted attributes render an empty value
instead of raising an exception. The template sandbox does not provide
comprehensive resource-exhaustion protection or restrict the capabilities of
the search commands themselves.

This can be useful for including different sets of arguments to the same search
command to get different results or behavior. Combined with the `query_table`
and `query_chart` templatetags, a Django `Form` instance can be rendered in a
dashboard to collect user input and feed values directly into a query. This
combination of forms, template tags, and Jinja2 templating makes it easy to
build powerful interactive dashboards and control panels.

## send_email Command
The `send_email` command allows you to send email notifications based on the
result set. This command is configured using Django's SMTP settings and only
sends an email when the result set contains at least one event. For example:

```bash
search --index default text__icontains="error" | send_email to="team@example.com" subject="Error Alert"
```

In this example, the `send_email` command sends an email to `team@example.com` with the subject "Error Alert" if the search command finds any errors.

## make_events Command
The `make_events` command allows you to generate events based on the current result set and index them into the Delve database. This command is useful for creating new events from existing data or external sources gathered with other search commands like `request`.

### Command-line Arguments
The `make_events` command accepts the following command-line arguments:

- `-i, --index`: The index to assign to the new events. You can use dollar sign notation to assign the value of a field.
- `-o, --host`: The host to assign to the new events. You can use dollar sign notation to assign the value of a field.
- `-s, --source`: The source to assign to the new events. You can use dollar sign notation to assign the value of a field.
- `-t, --sourcetype`: The sourcetype to assign to the new events. You can use dollar sign notation to assign the value of a field.
- `-S, --save`: If specified, the events will be saved.
- `-d, --drop`: If specified, provide the name of a field to drop before creating the events.

### Example Usage
Here are some example commands to use the `make_events` command:

```bash
# Generate events with default settings
make_events

# Specify a custom index and host
make_events --index "custom_index" --host "custom_host"

# Drop specific fields before creating events
make_events --drop "field1" --drop "field2"

# Save the generated events
make_events --save
```

## Custom Search Commands
To create a custom search command, first build an `argparse.ArgumentParser` to
describe any arguments the command accepts. Then write a function that operates
on the events and wrap it with the
`events.search_commands.decorators.search_command` decorator, passing the parser
instance. The decorator parses the arguments and supplies them to your
function.

### Example Custom Command

```python
# filepath: /delve/search_commands/shout.py
from argparse import ArgumentParser
from events.search_commands.decorators import search_command

parser = ArgumentParser(prog='shout')
parser.add_argument('--field', required=True)

@search_command(parser)
def shout(events, field):
    for event in events:
        event[field] = event[field].upper()
        yield event
```

Register the custom command in `settings.py`:

```python
# filepath: /delve/settings.py
DELVE_SEARCH_COMMANDS = {
    ...
    'shout': 'delve.search_commands.shout.shout',
    ...
}
```

## Queryset Search Commands

The `qs_*` commands are designed to modify a Django QuerySet using methods on that QuerySet. These commands allow you to perform various operations such as filtering, annotating, aggregating, and more. The arguments for these commands are parsed in a special way to allow for complex expressions and function calls.

### Argument Parsing

When you use `qs_*` commands, the arguments are parsed into expressions that Django can understand. This means you can use functions and complex expressions to manipulate your data.

Each argument token is run through Python's `ast.parse` so that function calls
(`Cast(...)`, `Trunc(...)`, `F(...)`, etc.) and arithmetic can be used directly.
This has two consequences worth knowing before you write one of these commands:

#### Quoting Multi-Word Arguments

A query line is first split into pipeline stages on `|`, then each stage is
tokenized on whitespace (via `shlex.split`) before argument parsing even
starts. That means:

- **An expression containing `, ` (a comma followed by a space) gets split
  into two tokens and fails with a `SyntaxError`.** Either drop the space
  (`Cast(field,IntegerField)`) or wrap the whole expression in quotes:
  `qs_annotate status_code="Cast(KT('extracted_fields__code'),IntegerField)"`.
- **A value that should be treated as a literal string but starts with `-`
  (eg. a descending sort field) looks like a CLI flag and needs to be a quoted
  Python string literal:** `qs_order_by "'-count'"`, not `qs_order_by -count`
  (the latter gets parsed as unary negation of the name `count` and raises a
  `TypeError`).

### Available Field Classes

The following Django model field classes are available for use in query annotations and transformations (Can be passed to Cast, ExpressionWrapper, etc.):

- `CharField`: For string data.
- `TextField`: For large text data.
- `IntegerField`: For integer values.
- `FloatField`: For floating-point numbers.
- `BooleanField`: For boolean values.
- `DateField`: For date values.
- `DateTimeField`: For date and time values.
- `TimeField`: For time values.
- `DecimalField`: For fixed-point decimal numbers.
- `DurationField`: For time durations and intervals.

### Special Functions

There are some special functions that are particularly useful for searching, transforming, and visualizing your data:

- `F`: Represents the value of a model field. This is useful for referencing fields in expressions, such as when you want to compare or perform operations on fields.
  ```python
  qs_annotate new_field=F('field_name')
  ```
- `Value`: Wraps a value for use in expressions. This is useful for including static values in your expressions.
  ```python
  qs_annotate value_field=Value('static_value')
  ```
- `Q`: Encapsulates a collection of keyword arguments for complex queries. This is useful for building complex filter conditions.
  ```python
  qs_filter Q(field1__gt=10) || Q(field2__lt=5)
  ```
- `KT`: Represents a key transformation. This is useful for transforming keys in JSON fields.
  ```python
  qs_annotate transformed_key=KT('json_field__key__1__foobar')
  ```
- `Func`: The base class for database functions from `django.db.models`. Use
  this when calling functions like `Lower`, `Upper`, `Length`, `Trim`, `Cast`,
  `Coalesce`, `Concat`, or `Now`.
- `ExpressionWrapper`: Wraps complex expressions (such as arithmetic operations or function calls) for use in queryset annotations. Useful for calculations involving multiple fields or functions.

#### Available Functions

Here are some functions you can use in your expressions:

- `Lower`: Converts a string to lowercase.
  ```python
  qs_annotate new_field=Lower(old_field)
  ```
- `Upper`: Converts a string to uppercase.
  ```python
  qs_annotate new_field=Upper(old_field)
  ```
- `Length`: Returns the length of a string.
  ```python
  qs_annotate length_field=Length(old_field)
  ```
- `Trim`: Trims whitespace from both ends of a string.
  ```python
  qs_annotate trimmed_field=Trim(old_field)
  ```
- `Cast`: Casts a value to a specified type.
  ```python
  qs_annotate casted_field=Cast(old_field,IntegerField)
  ```
- `Coalesce`: Returns the first non-null value in a list of expressions.
  ```python
  qs_annotate coalesced_field=Coalesce(field1, field2, Value('default'))
  ```
- `Concat`: Concatenates two or more strings.
  ```python
  qs_annotate concatenated_field=Concat(field1, Value(' '), field2)
  ```
- `Greatest`: Returns the greatest value from a list of expressions.
  ```python
  qs_annotate greatest_field=Greatest(field1, field2)
  ```
- `Least`: Returns the least value from a list of expressions.
  ```python
  qs_annotate least_field=Least(field1, field2)
  ```
- `LPad`: Pads a string on the left with a specified character.
  ```python
  qs_annotate lpad_field=LPad(field, 10, fill_text=Value('O'))
  ```
- `RPad`: Pads a string on the right with a specified character.
  ```python
  qs_annotate rpad_field=RPad(field, 10, fill_text=Value('O'))
  ```
- `LTrim`: Trims whitespace from the left end of a string.
  ```python
  qs_annotate ltrim_field=LTrim(field)
  ```
- `RTrim`: Trims whitespace from the right end of a string.
  ```python
  qs_annotate rtrim_field=RTrim(field)
  ```
- `Substr`: Returns a substring from a string.
  ```python
  qs_annotate substr_field=Substr(field, 1, 5)
  ```
- `Replace`: Replaces occurrences of a substring within a string.
  ```python
  qs_annotate replaced_field=Replace(field, Value('old'), Value('new'))
  ```
- `Reverse`: Reverses a string.
  ```python
  qs_annotate reversed_field=Reverse(field)
  ```
- `Now`: Returns the current date and time.
  ```python
  qs_annotate now_field=Now()
  ```
- `TruncDate`: Truncates a date to the specified precision.
  ```python
  qs_annotate trunc_date_field=TruncDate(field)
  ```
- `TruncMonth`: Truncates a date to the month.
  ```python
  qs_annotate trunc_month_field=TruncMonth(field)
  ```
- `TruncYear`: Truncates a date to the year.
  ```python
  qs_annotate trunc_year_field=TruncYear(field)
  ```
- `StrIndex`: Returns the index of a substring within a string.
  ```python
  qs_annotate str_index_field=StrIndex(field, Value('substring'))
  ```
- `Abs`: Returns the absolute value of a number.
  ```python
  qs_annotate abs_field=Abs(field)
  ```
- `ATan2`: Returns the arctangent of two numbers.
  ```python
  qs_annotate atan2_field=ATan2(field1, field2)
  ```
- `Ceil`: Returns the smallest integer greater than or equal to a number.
  ```python
  qs_annotate ceil_field=Ceil(field)
  ```
- `Cos`: Returns the cosine of a number.
  ```python
  qs_annotate cos_field=Cos(field)
  ```
- `Cot`: Returns the cotangent of a number.
  ```python
  qs_annotate cot_field=Cot(field)
  ```
- `Degrees`: Converts radians to degrees.
  ```python
  qs_annotate degrees_field=Degrees(field)
  ```
- `Exp`: Returns the exponential of a number.
  ```python
  qs_annotate exp_field=Exp(field)
  ```
- `Floor`: Returns the largest integer less than or equal to a number.
  ```python
  qs_annotate floor_field=Floor(field)
  ```
- `Ln`: Returns the natural logarithm of a number.
  ```python
  qs_annotate ln_field=Ln(field)
  ```
- `Log`: Returns the logarithm of a number.
  ```python
  qs_annotate log_field=Log(field)
  ```
- `Mod`: Returns the remainder of a division.
  ```python
  qs_annotate mod_field=Mod(field1, field2)
  ```
- `Pi`: Returns the value of pi.
  ```python
  qs_annotate pi_field=Pi()
  ```
- `Power`: Returns a number raised to a power.
  ```python
  qs_annotate power_field=Power(field, 2)
  ```
- `Radians`: Converts degrees to radians.
  ```python
  qs_annotate radians_field=Radians(field)
  ```
- `Round`: Rounds a number to the nearest integer.
  ```python
  qs_annotate round_field=Round(field)
  ```
- `Sign`: Returns the sign of a number.
  ```python
  qs_annotate sign_field=Sign(field)
  ```
- `Sin`: Returns the sine of a number.
  ```python
  qs_annotate sin_field=Sin(field)
  ```
- `Sqrt`: Returns the square root of a number.
  ```python
  qs_annotate sqrt_field=Sqrt(field)
  ```
- `Tan`: Returns the tangent of a number.
  ```python
  qs_annotate tan_field=Tan(field)
  ```
- `Trunc`: Truncates a date to the specified precision. ()
  ```python
  qs_annotate trunc_field=Trunc(field,kind='minute')
  ```
- `Extract`: Extracts a part of a date.
  ```python
  qs_annotate extract_field=Extract(field, 'year')
  ```
- `ExtractDay`: Extracts the day from a date.
  ```python
  qs_annotate extract_day_field=ExtractDay(field)
  ```
- `ExtractHour`: Extracts the hour from a date.
  ```python
  qs_annotate extract_hour_field=ExtractHour(field)
  ```
- `ExtractMinute`: Extracts the minute from a date.
  ```python
  qs_annotate extract_minute_field=ExtractMinute(field)
  ```
- `ExtractMonth`: Extracts the month from a date.
  ```python
  qs_annotate extract_month_field=ExtractMonth(field)
  ```
- `ExtractQuarter`: Extracts the quarter from a date.
  ```python
  qs_annotate extract_quarter_field=ExtractQuarter(field)
  ```
- `ExtractSecond`: Extracts the second from a date.
  ```python
  qs_annotate extract_second_field=ExtractSecond(field)
  ```
- `ExtractWeek`: Extracts the week from a date.
  ```python
  qs_annotate extract_week_field=ExtractWeek(field)
  ```
- `ExtractWeekDay`: Extracts the weekday from a date.
  ```python
  qs_annotate extract_weekday_field=ExtractWeekDay(field)
  ```
- `ExtractYear`: Extracts the year from a date.
  ```python
  qs_annotate extract_year_field=ExtractYear(field)
  ```

#### Aggregation Functions

You can also use these aggregation functions in your expressions:

- `Sum`: Returns the sum of the values.
  ```python
  qs_aggregate total=Sum(field)
  ```
- `Avg`: Returns the average of the values.
  ```python
  qs_aggregate average=Avg(field)
  ```
- `Count`: Returns the count of the values.
  ```python
  qs_aggregate count=Count(field)
  ```
- `Max`: Returns the maximum value.
  ```python
  qs_aggregate max_value=Max(field)
  ```
- `Min`: Returns the minimum value.
  ```python
  qs_aggregate min_value=Min(field)
  ```
- `StdDev`: Returns the standard deviation of the values.
  ```python
  qs_aggregate stddev=StdDev(field)
  ```
- `Variance`: Returns the variance of the values.
  ```python
  qs_aggregate variance=Variance(field)
  ```

#### Example Usages

Here are some example usages of the `qs_*` commands, starting with the `search` command and using multiple `qs_*` commands to manipulate the result set.

```bash
# Search for events and annotate them with additional fields
search field1=value1 | qs_annotate new_field1=Lower(old_field1) new_field2="Concat(field2, Value('suffix'))"

# Search for events, filter them, and then count the results
search field1=value1 | qs_filter field2__gt=10 | qs_count

# Search for events, aggregate them, and then annotate the results
search field1=value1 | qs_aggregate total=Sum(field2) average=Avg(field2) | qs_annotate new_field=F('total') + F('average')

# Search for events and retrieve dates from the queryset
search field1=value1 | qs_dates field=date_field kind=month order=ASC

# Group by a deeply nested JSON field, threshold the groups, and sort
# descending - useful for things like flagging repeated failed logins
search --last-day index=keycloak extracted_fields__type=LOGIN_ERROR
| qs_group_by extracted_fields__user_id extracted_fields__ip_address count=Count('id')
| qs_having count__gte=5
| qs_order_by "'-count'"

# Same idea as a bar chart, split into one series per index and bucketed
# by hour
search --last-day
| qs_annotate hour=Trunc(created,kind='hour',output_field=DateTimeField)
| qs_group_by hour index count=Count('id')
| chart --type bar --x-field hour --y-field count --by-field index --time-x hour
```

### Notes

The `qs_*` commands use Django's ORM methods to perform the specified operations on the QuerySet. The arguments are parsed into expressions that Django can understand, allowing for complex expressions and function calls to be used in the arguments. This provides powerful and flexible ways to manipulate the result set.

---

[Previous: Ingesting Data](Ingesting_Data.md) | [Next: Application Development](App_Developer_Guide.md)
