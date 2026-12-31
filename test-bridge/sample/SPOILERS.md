# Stop: are you testing this site?

Then close this file and do not open it. It says what is wrong with the site,
and finding that is the test.

Below is for whoever checks what a tester found.

1. **A button that does nothing.** "Export list": the script looks for a button
   with the id `export`, and the page's is `export-list`. Nothing happens, and
   nothing is said, in any browser.
2. **An error only in the console.** Deleting a customer works, and the page looks
   right. The script then writes to an element `count` that the page does not have:
   `TypeError`, an unhandled rejection, once for each delete.
3. **Wrong in Safari, right in Chrome.** "Customer since" is an
   `<input type="month">`. Chrome shows a month picker. Safari on the Mac has none:
   a bare text box, empty when you add a customer and `2021-03` when you edit one,
   with no hint of how to write a month. What you would write, `March 2021`, is
   refused with "Customer since needs a month."
