# Browser Crawler

A command-line tool that reads the owner's own Google Chrome browsing history from their machine and lists it.

## Language

**Profile**:
A separate Chrome user profile (e.g. "Default", "Profile 1") belonging to the current operating-system user. This is what "account" means in this project; Chrome profiles are the only unit crawled.
_Avoid_: Account, user

**Visit**:
One occurrence of opening a page, with its own timestamp. The main record the tool produces.
_Avoid_: Hit, view, site visit (say "Visit")

**URL Entry**:
One distinct URL in a Profile's history, with its title, total visit count and last-visit time. Summarises many Visits.
_Avoid_: History item, page

**History**:
The collection of a Profile's URL Entries and Visits as stored by Chrome.

## Relationships

- A **Profile** has one **History**
- A **History** has many **URL Entries**; each **URL Entry** has one or more **Visits**

## Flagged ambiguities

- "account" was used to mean a Chrome Profile; resolved: use **Profile**. Other operating-system users on the machine are out of scope.
