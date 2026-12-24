// What the operator confirms before a full inventory sync leaves the page.
//
// Two pages start one, both from a button named Full Reset: the settings page
// (syncGAMInventory in static/js/tenant_settings.js) and the inventory page (syncInventory
// in templates/inventory_unified.html). A full sync fetches everything from Google Ad
// Manager and then removes the stored items it no longer returns, so both pages ask through
// this one function and the text is stated once.
const FULL_RESET_CONFIRMATION =
    "Run a full reset of this tenant's inventory?\n\n" +
    'A full reset fetches all inventory from Google Ad Manager, then removes stored items that ' +
    'Google Ad Manager no longer returns. It can take several minutes. ' +
    'If it fails, the stored inventory stays as it is.';

function confirmFullInventorySync() {
    return confirm(FULL_RESET_CONFIRMATION);
}
