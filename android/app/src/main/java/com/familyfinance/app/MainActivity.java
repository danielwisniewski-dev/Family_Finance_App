package com.familyfinance.app;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.TimePickerDialog;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.ArrayAdapter;
import android.widget.AdapterView;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;
import android.widget.Switch;

import com.familyfinance.app.api.FamilyFinanceApi;
import com.familyfinance.app.api.ApiException;
import com.familyfinance.app.model.AppDiagnostics;
import com.familyfinance.app.model.BudgetDetail;
import com.familyfinance.app.model.BudgetGroup;
import com.familyfinance.app.model.BudgetMonth;
import com.familyfinance.app.model.BudgetCategory;
import com.familyfinance.app.model.BudgetSummary;
import com.familyfinance.app.model.CashAccount;
import com.familyfinance.app.model.ExpectedBill;
import com.familyfinance.app.model.MerchantRule;
import com.familyfinance.app.model.NotificationEvent;
import com.familyfinance.app.model.Payday;
import com.familyfinance.app.model.PaydaySchedule;
import com.familyfinance.app.model.PlannedIncome;
import com.familyfinance.app.model.ProvisionFunds;
import com.familyfinance.app.model.BankRefreshStatus;
import com.familyfinance.app.model.SetupStatus;
import com.familyfinance.app.model.TransactionAssignment;
import com.familyfinance.app.model.TransactionDetail;
import com.familyfinance.app.state.BudgetScreenState;
import com.familyfinance.app.state.CheckInStreak;
import com.familyfinance.app.state.CelebrationPolicy;
import com.familyfinance.app.state.ConnectionSettings;
import com.familyfinance.app.state.DashboardText;
import com.familyfinance.app.state.EncouragementMessages;
import com.familyfinance.app.state.LoginErrorMessages;
import com.familyfinance.app.state.MoneyFormatter;
import com.familyfinance.app.state.PendingFundAction;
import com.familyfinance.app.state.SecureSessionStore;
import com.familyfinance.app.state.DemoModeStore;
import com.familyfinance.app.state.SessionGeneration;
import com.familyfinance.app.state.SelectedCategoryAssigner;
import com.familyfinance.app.state.TransactionReviewState;
import com.familyfinance.app.ui.CelebrationOverlay;
import com.familyfinance.app.ui.HouseholdIllustrationView;
import com.plaid.link.OpenPlaidLink;
import com.plaid.link.configuration.LinkTokenConfiguration;
import com.plaid.link.result.LinkResult;
import com.plaid.link.result.LinkSuccess;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.LinkedHashSet;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.Set;
import java.util.HashSet;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.time.LocalDate;
import java.time.LocalTime;
import java.time.YearMonth;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;

import java.io.OutputStream;

public final class MainActivity extends Activity {
    static final String PREFS = "family_finance";
    private static final String TRANSACTION_SELECTION_TITLE = "Choose multiple transactions";
    private static final int REQUEST_REMINDER_PERMISSION = 101;
    private DailyReminder dailyReminder;
    private Runnable refreshReminderSetting;
    private static final String DEFAULT_BASE_URL = BuildConfig.DEFAULT_BACKEND_URL;
    private static final int DEFAULT_BUDGET_MONTH_ID = 0; // Resolve the household's active month after login.
    private static final String PREF_LAST_BUDGET_CHECK_DATE = "last_budget_check_date";
    private static final String PREF_BUDGET_CHECK_STREAK = "budget_check_streak";
    private static final String PREF_BEST_BUDGET_CHECK_STREAK = "best_budget_check_streak";
    private static final String PREF_LAST_REVIEW_CLEAR_DATE = "last_review_clear_date";
    private static final String PREF_REVIEW_CLEAR_STREAK = "review_clear_streak";

    private static final String PREF_CELEBRATIONS = "celebration_animations";
    private Typeface headingFont;
    private static final Typeface LABEL_FONT = Typeface.create("sans-serif-medium", Typeface.NORMAL);
    private static final int COLOR_BACKGROUND = 0xFFE3EDE3;
    private static final int COLOR_SURFACE = 0xFFF8F7EE;
    private static final int COLOR_SURFACE_ALT = 0xFFD4E6D9;
    private static final int COLOR_TEXT = 0xFF203A2D;
    private static final int COLOR_MUTED = 0xFF506455;
    private static final int COLOR_BORDER = 0xFFB9CDBB;
    private static final int COLOR_PRIMARY = 0xFF246449;
    private static final int COLOR_PRIMARY_DARK = 0xFF194D3A;
    private static final int COLOR_GOLD_BG = 0xFFF8E7BF;
    private static final int COLOR_GOLD_TEXT = 0xFF6B4913;
    private static final int COLOR_WARNING_BG = 0xFFFFF4D7;
    private static final int COLOR_WARNING_TEXT = 0xFF76510A;
    private static final int COLOR_DANGER_BG = 0xFFFFECE8;
    private static final int COLOR_DANGER_TEXT = 0xFF9A3427;
    private static final int COLOR_SUCCESS_BG = 0xFFD7EBD9;
    private static final int COLOR_SUCCESS_TEXT = 0xFF155C35;

    private ExecutorService executor = Executors.newSingleThreadExecutor();
    private final ExecutorService cleanupExecutor = Executors.newSingleThreadExecutor();
    private final SessionGeneration sessionGeneration = new SessionGeneration();
    private final ThreadLocal<RequestScope> requestScope = new ThreadLocal<>();
    private DemoModeStore demoStore;
    private boolean demoMode;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    private LinearLayout root;
    private String baseUrl;
    private int budgetMonthId;
    private int currentUserId;
    private int householdId;
    private String currentUserName;
    private String householdName;
    private String authToken;
    private FamilyFinanceApi api;
    private BudgetSummary summary;
    private BudgetDetail budgetDetail;
    private List<BudgetMonth> budgetMonths = new ArrayList<>();
    private List<TransactionDetail> transactions = new ArrayList<>();
    private List<TransactionDetail> reviewQueue = new ArrayList<>();
    private List<CashAccount> accounts = new ArrayList<>();
    private List<MerchantRule> merchantRules = new ArrayList<>();
    private List<NotificationEvent> notifications = new ArrayList<>();
    private int unreadNotificationCount;
    private int exportRequestCode;
    private long exportGeneration;
    private String householdTimezone = "";
    private final OpenPlaidLink plaidLink = new OpenPlaidLink();
    private JSONObject bankStatus = new JSONObject();
    private boolean reviewingQueue;
    private String currentScreen = "";
    private volatile boolean destroyed;
    private boolean savedConnectionReset;
    private ProvisionFunds provisionFunds;
    private boolean fundActionRunning;
    private boolean bankActionRunning;
    private boolean foreground;
    private boolean automaticSyncPending = true;
    private boolean automaticSyncRunning;
    private String automaticSyncError = "";
    private TextView dashboardSyncLabel;
    private LinearLayout dashboardSyncNotice;
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        headingFont = getResources().getFont(R.font.heading);
        if (!BuildConfig.DEBUG) getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        demoStore = new DemoModeStore(this);
        dailyReminder = new DailyReminder(this);
        loadPreferences();
        retryDemoCleanup();
        if (demoMode && (authToken == null || authToken.isEmpty())) {
            handleDemoExpired();
        } else if (savedConnectionReset) {
            showLogin("The saved connection was invalid and has been reset. Open First-time setup to check it, then log in.");
        } else if (authToken == null || authToken.isEmpty()) {
            showLogin(null);
        } else {
            showLoading("Loading dashboard...");
            refreshData(this::showDashboard);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        foreground = true;
        dailyReminder.foregroundChanged(true, !authToken.isEmpty());
        if (refreshReminderSetting != null) refreshReminderSetting.run();
        automaticSyncPending = true;
        maybeSyncOnOpen();
    }

    @Override
    protected void onPause() {
        foreground = false;
        dailyReminder.foregroundChanged(false, !authToken.isEmpty());
        super.onPause();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQUEST_REMINDER_PERMISSION) {
            dailyReminder.refreshSchedule();
            if (refreshReminderSetting != null) refreshReminderSetting.run();
        }
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        mainHandler.removeCallbacksAndMessages(null);
        executor.shutdownNow();
        cleanupExecutor.shutdownNow();
        super.onDestroy();
    }

    private static final class RequestScope {
        final long generation;
        final FamilyFinanceApi api;
        final SharedPreferences preferences;
        final int monthId;
        final String monthPreferenceKey;
        RequestScope(long generation, FamilyFinanceApi api, SharedPreferences preferences, int monthId, String monthPreferenceKey) {
            this.generation = generation;
            this.api = api;
            this.preferences = preferences;
            this.monthId = monthId;
            this.monthPreferenceKey = monthPreferenceKey;
        }
    }

    private void executeForSession(Runnable operation) {
        RequestScope captured = new RequestScope(sessionGeneration.current(), api, preferences(), budgetMonthId, monthPreferenceKey());
        executor.execute(() -> {
            if (!sessionGeneration.accepts(captured.generation) || destroyed) return;
            requestScope.set(captured);
            try { operation.run(); }
            finally { requestScope.remove(); }
        });
    }

    private void advanceSession() {
        sessionGeneration.advance();
        exportRequestCode = 0;
        executor.shutdownNow();
        // A slow abandoned demo request must not hold the restored real UI in its queue.
        executor = Executors.newSingleThreadExecutor();
    }

    private FamilyFinanceApi currentApi() {
        RequestScope scope = requestScope.get();
        return scope == null ? api : scope.api;
    }

    private int requestMonthId() {
        RequestScope scope = requestScope.get();
        return scope == null ? budgetMonthId : scope.monthId;
    }

    private SharedPreferences preferences() {
        RequestScope scope = requestScope.get();
        return scope != null ? scope.preferences : demoMode ? demoStore.preferences() : getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    private SecureSessionStore secureSession() {
        return demoMode ? demoStore.session() : new SecureSessionStore(this);
    }

    private void postIfActive(Runnable action) {
        RequestScope scope = requestScope.get();
        long captured = scope == null ? sessionGeneration.current() : scope.generation;
        mainHandler.post(() -> {
            if (!destroyed && !isFinishing() && sessionGeneration.accepts(captured)) action.run();
        });
    }

    @Override
    public void onBackPressed() {
        if (getString(R.string.app_name).equals(currentScreen)) {
            return;
        }
        if ("Assignment stopped".equals(currentScreen)) {
            refreshData(() -> showTransactions(true));
            return;
        }
        if ("First-Time Setup".equals(currentScreen)) {
            showLogin(null);
            return;
        }
        if ("Create Household".equals(currentScreen)) {
            showConnectionSetup(null);
            return;
        }
        if (authToken != null && !authToken.isEmpty() && !"Dashboard".equals(currentScreen)) {
            if ("Edit merchant rule".equals(currentScreen)) {
                showMerchantRules();
            } else if ("Merchant rules".equals(currentScreen)) {
                showTransactions(reviewingQueue);
            } else if ("Transaction Detail".equals(currentScreen) || TRANSACTION_SELECTION_TITLE.equals(currentScreen)) {
                showTransactions(reviewingQueue);
            } else if ("Fund Detail".equals(currentScreen) || "Edit Fund".equals(currentScreen)
                    || "Add Fund".equals(currentScreen) || "Set Aside Money".equals(currentScreen)
                    || "Release Money".equals(currentScreen) || "Move Between Funds".equals(currentScreen)) {
                showFunds();
            } else {
                showDashboard();
            }
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (exportRequestCode != 0 && requestCode == exportRequestCode) {
            exportRequestCode = 0;
            if (sessionGeneration.accepts(exportGeneration) && resultCode == RESULT_OK && data != null && data.getData() != null) {
                saveHouseholdExport(data.getData());
            }
            return;
        }
        if (demoMode || requestCode < 10000) return;
        JSONObject attempt = savedBankAttempt();
        if (attempt == null || attempt.optInt("request_code") != requestCode) return;
        LinkResult result = plaidLink.parseResult(resultCode, data);
        if (result instanceof LinkSuccess) {
            LinkSuccess success = (LinkSuccess) result;
            rememberBankResult(attempt, success.getPublicToken(), success.getMetadata().getLinkSessionId());
        } else {
            cancelPendingBankLink(attempt);
        }
    }

    private String monthPreferenceKey() {
        return demoMode ? "budget_month_id" : "selected_budget_month:" + baseUrl + ":" + householdId + ":" + currentUserId;
    }

    private LocalDate householdDate() {
        try {
            return LocalDate.now(ZoneId.of(householdTimezone));
        } catch (java.time.DateTimeException exception) {
            return LocalDate.now();
        }
    }

    private void loadPreferences() {
        demoMode = demoStore.isEnabled();
        SharedPreferences prefs = preferences();
        try {
            baseUrl = ConnectionSettings.normalizeBaseUrl(prefs.getString("base_url", DEFAULT_BASE_URL), BuildConfig.DEBUG);
        } catch (IllegalArgumentException exception) {
            baseUrl = DEFAULT_BASE_URL;
            savedConnectionReset = true;
            secureSession().clear();
            prefs.edit().putString("base_url", DEFAULT_BASE_URL)
                    .remove("auth_token").remove("current_user_id").remove("current_user_name")
                    .remove("household_id").remove("household_name").remove("session_expires_at").apply();
        }
        // Legacy plaintext tokens are deliberately discarded; a fresh login encrypts the new session.
        if (prefs.contains("auth_token")) prefs.edit().remove("auth_token").commit();
        authToken = secureSession().load(baseUrl);
        currentUserId = prefs.getInt("current_user_id", 0);
        householdId = prefs.getInt("household_id", 0);
        currentUserName = prefs.getString("current_user_name", "");
        householdName = prefs.getString("household_name", "");
        householdTimezone = prefs.getString("household_timezone", "");
        if (!demoMode && prefs.contains("budget_month_id")) {
            SharedPreferences.Editor migration = prefs.edit().remove("budget_month_id");
            if (!authToken.isEmpty() && householdId > 0 && currentUserId > 0 && !prefs.contains(monthPreferenceKey())) {
                migration.putInt(monthPreferenceKey(), prefs.getInt("budget_month_id", DEFAULT_BUDGET_MONTH_ID));
            }
            migration.commit();
        }
        budgetMonthId = authToken.isEmpty() ? DEFAULT_BUDGET_MONTH_ID
                : prefs.getInt(monthPreferenceKey(), DEFAULT_BUDGET_MONTH_ID);
        api = demoMode ? FamilyFinanceApi.demo(baseUrl, authToken) : new FamilyFinanceApi(baseUrl, authToken);
        dailyReminder.sessionChanged(!authToken.isEmpty());
    }

    private void saveConnectionPreferences(String newBaseUrl, int newBudgetMonthId) {
        RequestScope scope = requestScope.get();
        if (scope != null) {
            if (sessionGeneration.accepts(scope.generation)) {
                scope.preferences.edit().putInt(scope.monthPreferenceKey, newBudgetMonthId).apply();
                postIfActive(this::loadPreferences);
            }
            return;
        }
        newBaseUrl = ConnectionSettings.normalizeBaseUrl(newBaseUrl, BuildConfig.DEBUG);
        if (ConnectionSettings.requiresNewSession(baseUrl, newBaseUrl)) {
            clearSession();
            newBudgetMonthId = DEFAULT_BUDGET_MONTH_ID;
        }
        SharedPreferences.Editor update = preferences().edit().putString("base_url", newBaseUrl);
        if (!authToken.isEmpty()) update.putInt(monthPreferenceKey(), newBudgetMonthId);
        update.apply();
        loadPreferences();
    }

    private boolean saveAuthSession(String token, JSONObject user, JSONObject household, long expiresAt) {
        if (token.isEmpty() || user == null || household == null || !secureSession().save(token, baseUrl)) {
            showLogin("The phone could not securely save your session. Please try logging in again.");
            return false;
        }
        preferences()
                .edit()
                .remove("auth_token")
                .putInt("current_user_id", user.optInt("id"))
                .putString("current_user_name", user.optString("name"))
                .putInt("household_id", household.optInt("id"))
                .putString("household_name", household.optString("name"))
                .putString("household_timezone", household.optString("timezone", ""))
                .putLong("session_expires_at", expiresAt)
                .apply();
        loadPreferences();
        return true;
    }

    private void logout() {
        if (demoMode) { leaveDemoMode(); return; }
        FamilyFinanceApi previousApi = api;
        clearSession();
        showLoading("Signing out...");
        executeForSession(() -> {
            String message = "Logged out.";
            try { previousApi.logout(); }
            catch (ApiException exception) {
                if (exception.status != 401) message = "Signed out on this phone. The server could not be reached to revoke the session; it will expire automatically.";
            }
            String result = message;
            postIfActive(() -> showLogin(result));
        });
    }

    private void clearSession() {
        advanceSession();
        secureSession().clear();
        preferences()
                .edit()
                .remove("auth_token")
                .remove("current_user_id")
                .remove("current_user_name")
                .remove("household_id")
                .remove("household_name")
                .remove("household_timezone")
                .remove("session_expires_at")
                .apply();
        loadPreferences();
        clearFinancialData();
    }

    private void clearFinancialData() {
        provisionFunds = null;
        bankStatus = new JSONObject();
        fundActionRunning = false;
        bankActionRunning = false;
        automaticSyncRunning = false;
        automaticSyncPending = true;
        automaticSyncError = "";
        dashboardSyncLabel = null;
        dashboardSyncNotice = null;
        summary = null;
        budgetDetail = null;
        budgetMonths = new ArrayList<>();
        transactions = new ArrayList<>();
        reviewQueue = new ArrayList<>();
        accounts = new ArrayList<>();
        merchantRules = new ArrayList<>();
        notifications = new ArrayList<>();
        unreadNotificationCount = 0;
        reviewingQueue = false;
    }

    private void refreshData(Runnable afterLoad) {
        refreshData(afterLoad, false);
    }

    private void refreshData(Runnable afterLoad, boolean background) {
        int capturedMonth = budgetMonthId;
        if (authToken == null || authToken.isEmpty()) {
            showLogin("Log in to load your household data.");
            return;
        }
        executeForSession(() -> {
            try {
                if (householdTimezone.isEmpty()) {
                    JSONObject household = currentApi().getAccountSettings().optJSONObject("household");
                    String loadedTimezone = household == null ? "" : household.optString("timezone");
                    if (!loadedTimezone.isEmpty()) postIfActive(() -> {
                        householdTimezone = loadedTimezone;
                        preferences().edit().putString("household_timezone", loadedTimezone).apply();
                    });
                }
                List<BudgetMonth> loadedBudgetMonths = currentApi().getBudgetMonths();
                if (loadedBudgetMonths.isEmpty()) {
                    postIfActive(() -> {
                        budgetMonths = loadedBudgetMonths;
                        budgetDetail = null;
                        summary = null;
                        transactions = new ArrayList<>();
                        reviewQueue = new ArrayList<>();
                        accounts = new ArrayList<>();
                        merchantRules = new ArrayList<>();
                        notifications = new ArrayList<>();
                        unreadNotificationCount = 0;
                        afterLoad.run();
                    });
                    return;
                }
                int selectedBudgetMonthId = selectBudgetMonthId(loadedBudgetMonths);
                BudgetDetail loadedBudgetDetail = currentApi().getBudgetDetail(selectedBudgetMonthId);
                List<TransactionDetail> loadedTransactions = currentApi().getTransactions(selectedBudgetMonthId);
                List<TransactionDetail> loadedReviewQueue = currentApi().getReviewQueue(selectedBudgetMonthId);
                List<CashAccount> loadedAccounts = currentApi().getAccounts(selectedBudgetMonthId);
                JSONObject loadedBankStatus = currentApi().getBankStatus(selectedBudgetMonthId);
                List<MerchantRule> loadedMerchantRules = currentApi().getMerchantRules();
                List<NotificationEvent> loadedNotifications = currentApi().getNotifications(selectedBudgetMonthId);
                int loadedUnreadNotificationCount = currentApi().getUnreadNotificationCount(selectedBudgetMonthId);
                postIfActive(() -> {
                    if (background && budgetMonthId != capturedMonth) {
                        afterLoad.run();
                        return;
                    }
                    budgetDetail = loadedBudgetDetail;
                    summary = loadedBudgetDetail.summary;
                    budgetMonths = loadedBudgetMonths;
                    if (selectedBudgetMonthId != budgetMonthId) {
                        saveConnectionPreferences(baseUrl, selectedBudgetMonthId);
                    }
                    transactions = TransactionReviewState.newestFirst(loadedTransactions);
                    reviewQueue = TransactionReviewState.reviewOrder(loadedReviewQueue);
                    accounts = loadedAccounts;
                    bankStatus = loadedBankStatus;
                    merchantRules = loadedMerchantRules;
                    notifications = loadedNotifications;
                    unreadNotificationCount = loadedUnreadNotificationCount;
                    afterLoad.run();
                    maybeSyncOnOpen();
                });
            } catch (Exception exception) {
                postIfActive(() -> {
                    if (background) {
                        finishAutomaticSync("Bank data could not be reloaded. Your displayed data is unchanged.");
                        handleExpiredSession(exception);
                    } else {
                        clearFinancialData();
                        showError("Could not load backend data", exception);
                    }
                });
            }
        });
    }

    private int selectBudgetMonthId(List<BudgetMonth> months) {
        for (BudgetMonth month : months) {
            if (month.id == budgetMonthId) {
                return budgetMonthId;
            }
        }
        for (BudgetMonth month : months) {
            if (month.active) {
                return month.id;
            }
        }
        return months.get(0).id;
    }

    private void showConnectionSetup(String message) {
        beginScreen("First-Time Setup");
        if (message != null && !message.trim().isEmpty()) {
            addStatusCard("Setup status", message.trim(), COLOR_SURFACE_ALT, COLOR_PRIMARY_DARK);
        }
        addBody("Most phones can use the saved connection. Enter different details here if they were provided to you.");
        addSection("Connection details");
        EditText baseUrlInput = new EditText(this);
        baseUrlInput.setHint("Backend URL");
        baseUrlInput.setSingleLine(true);
        baseUrlInput.setText(baseUrl);
        root.addView(baseUrlInput);

        addButton("Save and return to login", () -> {
            if (saveSetupConnection(baseUrlInput)) showLogin("Connection saved. Log in to continue.");
        });

        addSection("Household setup");
        addBody("This check asks whether the server already has a household. It offers household creation only if the server is new; checking does not create or reset anything.");
        addSecondaryButton("Save and check household setup", () -> {
            if (saveSetupConnection(baseUrlInput)) checkHouseholdSetup();
        });
        addSecondaryButton("Back to login", () -> showLogin(null));
    }

    private boolean saveSetupConnection(EditText baseUrlInput) {
        try {
            saveConnectionPreferences(baseUrlInput.getText().toString(), budgetMonthId);
            return true;
        } catch (IllegalArgumentException exception) {
            toast(exception.getMessage());
            return false;
        }
    }

    private void checkHouseholdSetup() {
        String connectionUrl = baseUrl;
        showLoading("Checking household setup...");
        executeForSession(() -> {
            try {
                SetupStatus status = new FamilyFinanceApi(connectionUrl).getSetupStatus();
                postIfActive(() -> {
                    if (status.canInitialize) {
                        showFirstRunSetup(null);
                    } else if (status.initialized) {
                        showConnectionSetup("This server already has a household. Return to login and use your existing account.");
                    } else {
                        showConnectionSetup("Household creation is unavailable on this server. Check its setup before continuing.");
                    }
                });
            } catch (Exception exception) {
                postIfActive(() -> showConnectionSetup("Couldn't check household setup. Check the connection details and try again."));
            }
        });
    }

    private void showFirstRunSetup(String message) {
        beginScreen("Create Household");
        if (message != null && !message.trim().isEmpty()) {
            addStatusCard("Setup note", message.trim(), COLOR_WARNING_BG, COLOR_WARNING_TEXT);
        }
        addBody("This server is ready for its first household. Use the private setup details provided with the server.");
        addSection("Private household");
        EditText setupCodeInput = new EditText(this);
        setupCodeInput.setHint("Private setup code (provided with server setup)");
        setupCodeInput.setSingleLine(true);
        setupCodeInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        setupCodeInput.setSaveEnabled(false);
        root.addView(setupCodeInput);
        EditText householdInput = new EditText(this);
        householdInput.setHint("Household name");
        householdInput.setSingleLine(true);
        root.addView(householdInput);

        addSection("Primary local user");
        EditText danielName = new EditText(this);
        danielName.setSingleLine(true);
        danielName.setHint("First owner’s name");
        root.addView(danielName);
        EditText danielUsername = new EditText(this);
        danielUsername.setHint("Username");
        danielUsername.setSingleLine(true);
        root.addView(danielUsername);
        EditText danielEmail = new EditText(this);
        danielEmail.setHint("Email optional");
        danielEmail.setSingleLine(true);
        root.addView(danielEmail);
        EditText danielPassword = new EditText(this);
        danielPassword.setHint("Password");
        danielPassword.setSingleLine(true);
        danielPassword.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        root.addView(danielPassword);

        addSection(BuildConfig.DEBUG ? "Second owner (optional locally)" : "Second owner");
        EditText karaName = new EditText(this);
        karaName.setSingleLine(true);
        karaName.setHint("Second owner’s name");
        root.addView(karaName);
        EditText karaUsername = new EditText(this);
        karaUsername.setHint("Username");
        karaUsername.setSingleLine(true);
        root.addView(karaUsername);
        EditText karaEmail = new EditText(this);
        karaEmail.setHint("Email optional");
        karaEmail.setSingleLine(true);
        root.addView(karaEmail);
        EditText karaPassword = new EditText(this);
        karaPassword.setHint("Password");
        karaPassword.setSingleLine(true);
        karaPassword.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        root.addView(karaPassword);

        addButton("Create private household", () -> {
            String newBaseUrl = baseUrl;
            String householdName = householdInput.getText().toString().trim();
            String primaryUsername = danielUsername.getText().toString().trim();
            String primaryPassword = danielPassword.getText().toString();
            String primaryName = danielName.getText().toString();
            String primaryEmail = danielEmail.getText().toString();
            String spouseName = karaName.getText().toString();
            String spouseUsername = karaUsername.getText().toString().trim();
            String spouseEmail = karaEmail.getText().toString();
            String spousePassword = karaPassword.getText().toString();
            String setupCode = setupCodeInput.getText().toString().trim();
            if (!BuildConfig.DEBUG && (setupCode.isEmpty() || spouseUsername.isEmpty()
                    || primaryPassword.length() < 12 || spousePassword.length() < 12)) {
                toast("Enter the private setup code and both usernames. Each password needs at least 12 characters.");
                return;
            }
            if (householdName.isEmpty() || primaryUsername.isEmpty() || primaryPassword.isEmpty()) {
                toast("Household name, primary username, and primary password are required.");
                return;
            }
            showLoading("Creating private household...");
            executeForSession(() -> {
                try {
                    JSONArray users = new JSONArray();
                    users.put(setupUserJson(
                            primaryName,
                            primaryUsername,
                            primaryEmail,
                            primaryPassword
                    ));
                    if (!spouseUsername.isEmpty() || !spousePassword.isEmpty()) {
                        if (spouseUsername.isEmpty() || spousePassword.isEmpty()) {
                            throw new IllegalArgumentException("Second owner’s username and password must both be filled or both left blank.");
                        }
                        users.put(setupUserJson(
                                spouseName,
                                spouseUsername,
                                spouseEmail,
                                spousePassword
                        ));
                    }
                    new FamilyFinanceApi(newBaseUrl).initializeHousehold(householdName, users, setupCode);
                    postIfActive(() -> {
                        saveConnectionPreferences(newBaseUrl, budgetMonthId);
                        showLogin("Household created. Log in with the credentials you just set.");
                    });
                } catch (Exception exception) {
                    postIfActive(() -> showFirstRunSetup(exception.getMessage()));
                }
            });
        });
        addSecondaryButton("Back to first-time setup", () -> showConnectionSetup(null));
    }

    private JSONObject setupUserJson(String name, String username, String email, String password) throws Exception {
        JSONObject user = new JSONObject();
        user.put("name", name == null || name.trim().isEmpty() ? username.trim() : name.trim());
        user.put("username", username.trim());
        if (email != null && !email.trim().isEmpty()) {
            user.put("email", email.trim());
        }
        user.put("password", password);
        return user;
    }

    private void showLogin(String message) {
        beginScreen("Login");
        if (message != null && !message.trim().isEmpty()) {
            addStatusCard("Connection note", message.trim(), COLOR_WARNING_BG, COLOR_WARNING_TEXT);
        }
        addBody("Log in to your household.");
        EditText usernameInput = new EditText(this);
        usernameInput.setHint("Username or email");
        usernameInput.setSingleLine(true);
        root.addView(usernameInput);

        EditText passwordInput = new EditText(this);
        passwordInput.setHint("Password");
        passwordInput.setSingleLine(true);
        passwordInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        root.addView(passwordInput);

        addButton("Log in", () -> {
            int selectedBudgetMonthId = budgetMonthId;
            String connectionUrl = baseUrl;
            String username = usernameInput.getText().toString().trim();
            String password = passwordInput.getText().toString();
            if (username.isEmpty() || password.isEmpty()) {
                toast("Enter username/email and password.");
                return;
            }
            showLoading("Logging in...");
            executeForSession(() -> {
                try {
                    FamilyFinanceApi loginApi = new FamilyFinanceApi(connectionUrl);
                    JSONObject auth = loginApi.login(username, password);
                    postIfActive(() -> {
                        saveConnectionPreferences(connectionUrl, selectedBudgetMonthId);
                        if (!saveAuthSession(
                                auth.optString("token"),
                                auth.optJSONObject("user") == null ? new JSONObject() : auth.optJSONObject("user"),
                                auth.optJSONObject("household") == null ? new JSONObject() : auth.optJSONObject("household"),
                                auth.optLong("expires_at", Long.MAX_VALUE)
                        )) return;
                        showLoading("Loading dashboard...");
                        refreshData(this::showDashboard);
                    });
                } catch (Exception exception) {
                    postIfActive(() -> showLogin(LoginErrorMessages.fromException(exception)));
                }
            });
        });
        addSecondaryButton("Use an invitation", this::showInvitationOptions);
        addSecondaryButton("Recover password", () -> showPasswordRecovery(null));
        addSecondaryButton("First-time setup", () -> showConnectionSetup(null));
    }

    private EditText privateInput(String hint, boolean secret) {
        EditText input = new EditText(this);
        input.setHint(hint);
        input.setSingleLine(true);
        if (secret) {
            input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
            input.setSaveEnabled(false);
        }
        root.addView(input);
        return input;
    }

    private void showInvitationOptions() {
        beginScreen("Accept an invitation");
        addButton("Create your own private household", () -> showInvitationCode("create", null));
        addButton("Join a household and share its finances", () -> showInvitationCode("join", null));
        addSecondaryButton("Back to login", () -> showLogin(null));
    }

    private void showInvitationCode(String purpose, String message) {
        beginScreen("Household invitation");
        if (message != null) addWarning(message);
        EditText codeInput = privateInput("Invitation code", true);
        addButton("Check invitation", () -> {
            String code = codeInput.getText().toString().trim();
            if (code.isEmpty()) {
                toast("Enter your invitation code.");
                return;
            }
            showLoading("Checking invitation...");
            executeForSession(() -> {
                try {
                    JSONObject preview = currentApi().previewInvitation(code);
                    if (!purpose.equals(preview.optString("purpose"))) {
                        postIfActive(() -> showInvitationCode(purpose, "This invitation is for a different household action."));
                        return;
                    }
                    postIfActive(() -> showInvitationDetails(code, purpose, preview, null));
                } catch (Exception exception) {
                    postIfActive(() -> showInvitationCode(purpose, userFacingError(exception)));
                }
            });
        });
        addSecondaryButton("Back to invitation options", this::showInvitationOptions);
    }

    private void showInvitationDetails(String code, String purpose, JSONObject preview, String message) {
        boolean create = "create".equals(purpose);
        beginScreen(create ? "Create your private household" : "Join " + preview.optString("household_name"));
        if (message != null) addWarning(message);
        addBody(preview.optString("privacy"));
        EditText household = create ? privateInput("Household name", false) : null;
        EditText timezone = create ? privateInput("Household time zone", false) : null;
        if (timezone != null) timezone.setText(ZoneId.systemDefault().getId());
        EditText payday = create ? privateInput("Next payday YYYY-MM-DD (optional)", false) : null;
        EditText name = privateInput("Your display name", false);
        EditText username = privateInput("Your username", false);
        EditText email = privateInput("Email (optional)", false);
        EditText password = privateInput("Password (at least 12 characters)", true);
        CheckBox accept = new CheckBox(this);
        accept.setText(create ? "I understand who can access my household data"
                : "I agree to share finances with this household");
        root.addView(accept);
        addButton(create ? "Create household" : "Join and share finances", () -> {
            if (!accept.isChecked()) {
                toast("Confirm the household sharing terms.");
                return;
            }
            try {
                JSONObject payload = new JSONObject().put("code", code).put("purpose", purpose)
                        .put("name", name.getText().toString()).put("username", username.getText().toString())
                        .put("email", email.getText().toString()).put("password", password.getText().toString())
                        .put("confirm_sharing", true);
                if (create) {
                    payload.put("household_name", household.getText().toString())
                            .put("timezone", timezone.getText().toString().trim())
                            .put("next_payday", payday.getText().toString().trim());
                }
                showLoading("Completing your invitation...");
                executeForSession(() -> {
                    try {
                        JSONObject result = currentApi().redeemInvitation(payload);
                        postIfActive(() -> {
                            if (saveAuthSession(result.optString("token"), result.optJSONObject("user"),
                                    result.optJSONObject("household"), result.optLong("expires_at"))) {
                                refreshData(this::showDashboard);
                            }
                        });
                    } catch (Exception exception) {
                        postIfActive(() -> showInvitationDetails(code, purpose, preview, userFacingError(exception)
                                + " If you already finished enrollment, log in with the username and password you chose."));
                    }
                });
            } catch (org.json.JSONException exception) {
                toast("Could not prepare the invitation. Reopen it and try again.");
            }
        });
        addSecondaryButton("Back to login", () -> showLogin(null));
    }

    private void showPasswordRecovery(String message) {
        beginScreen("Recover password");
        if (message != null) addWarning(message);
        addBody("Contact your private Ledger operator to verify your identity and request a recovery code.");
        EditText code = privateInput("Recovery code", true);
        EditText password = privateInput("New password", true);
        addButton("Set new password", () -> {
            String value = code.getText().toString().trim();
            String replacement = password.getText().toString();
            if (value.isEmpty() || replacement.length() < 12) {
                toast("Enter the recovery code and a password of at least 12 characters.");
                return;
            }
            showLoading("Saving your new password...");
            executeForSession(() -> {
                try {
                    currentApi().recoverPassword(value, replacement);
                    postIfActive(() -> showLogin("Password replaced and earlier sessions signed out."));
                } catch (Exception exception) {
                    postIfActive(() -> showPasswordRecovery(userFacingError(exception)));
                }
            });
        });
        addSecondaryButton("Back to login", () -> showLogin(null));
    }

    private void showDashboard() {
        beginScreen("Dashboard");
        if (summary != null) {
            addDashboardMonthHeader();
            LocalDate today = LocalDate.now();
            addCheckInStreakCard(recordBudgetCheckInStreak(today), today);
        }
        if (summary == null) {
            if (budgetMonths.isEmpty()) {
                addStatusCard(
                        "Ready for a starter plan",
                        "No budget month exists yet for this household. Create one, then the dashboard will fill in from backend data.",
                        COLOR_SURFACE_ALT,
                        COLOR_PRIMARY_DARK
                );
                addButton("Create starter budget month", this::showStarterBudget);
            } else {
                addWarning("No summary loaded.");
            }
            addNav();
            return;
        }
        recordReviewClearStreakIfCleared();
        if (summary.forecastAvailable) {
            boolean lowCushion = summary.hasLowCushion();
            boolean reserveNeedsAttention = !summary.reserveIssues.isEmpty();
            String cushionTitle = reserveNeedsAttention ? "Provision funds need attention" : lowCushion ? "Cash cushion is tight"
                    : Boolean.FALSE.equals(summary.lowCushion) ? "Cushion looks steady" : "Cash after upcoming bills";
            LinearLayout cashCard = addHeroCard(
                    cushionTitle + "  \u203A",
                    MoneyFormatter.dollars(summary.cashAfterBillsCents),
                    (reserveNeedsAttention ? "Cash estimate needs review. " : "")
                            + (summary.reservedCashCents == null ? "Left after upcoming bills. About "
                            : "Left after upcoming bills and provision reserves. About ") + summary.daysUntilPayday + " day"
                            + (summary.daysUntilPayday == 1 ? "" : "s")
                            + " until payday. Included balance is "
                            + MoneyFormatter.dollars(summary.includedAccountBalanceCents)
                            + ".",
                    lowCushion || reserveNeedsAttention ? COLOR_WARNING_BG : COLOR_SURFACE_ALT,
                    lowCushion || reserveNeedsAttention ? COLOR_WARNING_TEXT : COLOR_PRIMARY_DARK
            );
            makeCardAction(cashCard, cushionTitle + ". " + MoneyFormatter.dollars(summary.cashAfterBillsCents)
                    + (summary.reservedCashCents == null ? " left after upcoming bills. " : " left after upcoming bills and provision reserves. ")
                    + summary.daysUntilPayday + " days until payday. Included balance is "
                    + MoneyFormatter.dollars(summary.includedAccountBalanceCents)
                    + ". Open " + (reserveNeedsAttention ? "provision funds." : "bills and paydays."),
                    reserveNeedsAttention ? this::showFunds : this::showBillsAndPaydays);
        } else {
            LinearLayout cashCard = addHeroCard("Included account balance  \u203A", MoneyFormatter.dollars(summary.includedAccountBalanceCents),
                    "Cash after bills is unavailable until you add an upcoming payday.");
            makeCardAction(cashCard, "Included account balance. " + MoneyFormatter.dollars(summary.includedAccountBalanceCents)
                    + ". Open accounts and settings.", this::showSettings);
            addButton("Set up paydays", this::showPaydaySchedules);
        }
        if (summary.reservedCashCents != null) {
            LinearLayout reserveCard = addMetricCard("Reserved for irregular expenses  \u203A",
                    MoneyFormatter.dollars(summary.reservedCashCents),
                    summary.forecastAvailable ? "Already protected in the cash cushion above. Plans become reserves only when you set money aside."
                            : "This portion of your included account balance is reserved. Add a payday to see your cash cushion.");
            makeCardAction(reserveCard, "Reserved for irregular expenses. "
                    + MoneyFormatter.dollars(summary.reservedCashCents) + ". Open provision funds.", this::showFunds);
            for (String issue : summary.dashboardReserveIssues) addWarning(issue);
        }
        if (reviewQueue.isEmpty()) {
            addAllCaughtUpCard(() -> showTransactions(true));
        } else addProgressCard(
                "Transaction review",
                reviewProgressValue(),
                reviewProgressPercent(),
                reviewProgressDetail(),
                () -> showTransactions(true)
        );
        addSection("Month at a glance");
        addDashboardMetric("Planned income", MoneyFormatter.dollars(summary.plannedIncomeTotalCents), "income planning", this::showIncomePlanning);
        addDashboardMetric("Assigned total", MoneyFormatter.dollars(summary.assignedTotalCents), "monthly budget", this::showBudget);
        addDashboardMetric("Remaining to assign", MoneyFormatter.dollars(summary.remainingToAssignCents), "monthly budget", this::showBudget);
        addDashboardMetric("Total spent", MoneyFormatter.dollars(summary.totalSpentCents), "transactions", () -> showTransactions(false));
        addDashboardMetric("Bills before next payday", summary.forecastAvailable
                ? MoneyFormatter.dollars(summary.billsBeforePaydayCents) : "Add a payday to calculate", "bills and paydays", this::showBillsAndPaydays);
        LinearLayout notificationsCard = addMetricCard("Unread notifications  \u203A",
                Integer.toString(unreadNotificationCount), null);
        makeCardAction(notificationsCard, "Unread notifications. " + unreadNotificationCount
                + ". Open notifications.", this::showNotifications);

        addSection("Categories needing attention");
        List<BudgetCategory> attention = summary.categoriesNeedingAttention();
        if (attention.isEmpty()) {
            LinearLayout categoriesCard = addStatusCard(
                    "No red flags right now  \u203A",
                    "No active categories are overspent this month.",
                    COLOR_SUCCESS_BG,
                    COLOR_SUCCESS_TEXT
            );
            makeCardAction(categoriesCard, "No active categories are overspent this month. Open monthly budget.", this::showBudget);
        } else {
            for (BudgetCategory category : attention) {
                addButton(
                        category.name + "  " + MoneyFormatter.dollars(category.remainingCents),
                        () -> showCategoryDetail(category.id)
                );
            }
        }
        addNav();
    }

    private void addDashboardMonthHeader() {
        LinearLayout card = cardLayout(COLOR_SURFACE_ALT, COLOR_BORDER);
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.addView(monthArrow(false));
        TextView month = displayText(DashboardText.budgetMonth(summary.month), 28, COLOR_PRIMARY_DARK, headingFont);
        month.setGravity(Gravity.CENTER);
        if (android.os.Build.VERSION.SDK_INT >= 28) month.setAccessibilityHeading(true);
        row.addView(month, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        row.addView(monthArrow(true));
        card.addView(row);
        dashboardSyncLabel = mutedText("");
        dashboardSyncLabel.setGravity(Gravity.CENTER);
        dashboardSyncLabel.setPadding(0, dp(6), 0, 0);
        card.addView(dashboardSyncLabel);
        dashboardSyncNotice = new LinearLayout(this);
        dashboardSyncNotice.setOrientation(LinearLayout.VERTICAL);
        card.addView(dashboardSyncNotice);
        root.addView(card);
        updateAutomaticSyncIndicator();
    }

    private Button monthArrow(boolean next) {
        Button arrow = new Button(this);
        arrow.setText(next ? "\u203A" : "\u2039");
        arrow.setTextSize(30);
        arrow.setTextColor(COLOR_PRIMARY_DARK);
        arrow.setContentDescription(next ? "Next budget month" : "Previous budget month");
        arrow.setPadding(0, 0, 0, 0);
        arrow.setMinWidth(0);
        arrow.setMinimumWidth(0);
        arrow.setBackground(new RippleDrawable(ColorStateList.valueOf(0x33246449),
                rounded(COLOR_SURFACE, COLOR_BORDER, 12), null));
        arrow.setLayoutParams(new LinearLayout.LayoutParams(dp(48), dp(48)));
        arrow.setOnClickListener(view -> navigateBudgetMonth(next, this::showDashboard));
        return arrow;
    }

    private void addDashboardMetric(String label, String value, String destination, Runnable action) {
        LinearLayout card = addMetricCard(label + "  \u203A", value, null);
        makeCardAction(card, label + ". " + value + ". Open " + destination + ".", action);
    }

    private void navigateBudgetMonth(boolean next, Runnable returnToScreen) {
        if (summary == null || householdId == 0) return;
        String sourceMonth = summary.month;
        int sourceId = summary.budgetMonthId;
        int sourceHousehold = householdId;
        String target = YearMonth.parse(sourceMonth).plusMonths(next ? 1 : -1).toString();
        showLoading("Checking budget month...");
        executeForSession(() -> {
            try {
                // Refresh first: the other spouse may already have created this month.
                List<BudgetMonth> months = currentApi().getBudgetMonths();
                BudgetMonth existing = findBudgetMonth(months, target);
                postIfActive(() -> {
                    budgetMonths = months;
                    if (existing != null) {
                        switchBudgetMonth(existing.id, returnToScreen);
                        return;
                    }
                    returnToScreen.run();
                    if (!next) {
                        toast("No budget exists for " + DashboardText.budgetMonth(target) + ".");
                        return;
                    }
                    new AlertDialog.Builder(this)
                            .setTitle("Create " + DashboardText.budgetMonth(target) + "?")
                            .setMessage("This month doesn't have a budget yet. Create it from "
                                    + DashboardText.budgetMonth(sourceMonth) + " and open it?")
                            .setNegativeButton("Cancel", null)
                            .setPositiveButton("Create month", (dialog, which) -> runMutation("Creating budget month...", () -> {
                                // Reuse an existing month after a lost response or creation on another phone.
                                BudgetMonth available = findBudgetMonth(currentApi().getBudgetMonths(), target);
                                int id = available == null
                                        ? currentApi().createBudgetMonth(sourceHousehold, target, sourceId) : available.id;
                                currentApi().activateBudgetMonth(id);
                                saveConnectionPreferences(baseUrl, id);
                            }, () -> refreshData(returnToScreen)))
                            .show();
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not check budget month", exception));
            }
        });
    }

    private BudgetMonth findBudgetMonth(List<BudgetMonth> months, String target) {
        for (BudgetMonth month : months) if (target.equals(month.month)) return month;
        return null;
    }

    private void switchBudgetMonth(int monthId, Runnable returnToScreen) {
        runMutation("Switching budget month...", () -> {
            currentApi().activateBudgetMonth(monthId);
            saveConnectionPreferences(baseUrl, monthId);
        }, () -> refreshData(returnToScreen));
    }

    private void showStarterBudget() {
        beginScreen("Starter Budget");
        addBody("Create the current budget month with starter categories. This will only work when this household has no budget months.");
        EditText nextPayday = new EditText(this);
        nextPayday.setHint("Next payday YYYY-MM-DD");
        nextPayday.setSingleLine(true);
        root.addView(nextPayday);
        addButton("Create current month", () -> {
            String payday = nextPayday.getText().toString().trim();
            if (payday.isEmpty()) {
                toast("Enter the next payday date.");
                return;
            }
            if (!isIsoDate(payday)) {
                toast("Next payday must use YYYY-MM-DD.");
                return;
            }
            runMutation(
                    "Creating starter budget...",
                    () -> {
                        int newMonthId = currentApi().createStarterBudget(payday);
                        currentApi().activateBudgetMonth(newMonthId);
                        saveConnectionPreferences(baseUrl, newMonthId);
                    },
                    () -> refreshData(this::showBudget)
            );
        });
        addNav();
    }

    private void showNotifications() {
        beginScreen("Notifications");
        addMetric("Unread", Integer.toString(unreadNotificationCount));
        addFact("Viewer", blankAsDash(currentUserName));
        addButton("Mark all read", () -> runMutation(
                "Marking notifications read...",
                () -> currentApi().markAllNotificationsRead(budgetMonthId),
                () -> refreshData(this::showNotifications)
        ));
        addSection("Accountability events");
        if (notifications.isEmpty()) {
            addBody("No notification events for this budget month.");
        } else {
            for (NotificationEvent notification : notifications) {
                addNotificationRow(notification);
            }
        }
        addNav();
    }

    private void showBudget() {
        beginScreen("Monthly Budget");
        if (summary == null || budgetDetail == null) {
            addStatusCard(
                    "No budget month loaded",
                    "Create a starter budget or reload after the backend is reachable.",
                    COLOR_WARNING_BG,
                    COLOR_WARNING_TEXT
            );
            if (budgetMonths.isEmpty()) {
                addButton("Create starter budget month", this::showStarterBudget);
            }
            addNav();
            return;
        }
        int streak = recordBudgetCheckInStreak(LocalDate.now()).days;
        addHeroCard(
                summary.month,
                MoneyFormatter.dollars(summary.remainingToAssignCents),
                "Remaining to assign. Check-in streak: " + streak + " day"
                        + (streak == 1 ? "" : "s") + "."
        );
        addFact("Planned income", MoneyFormatter.dollars(summary.plannedIncomeTotalCents));
        addFact("Assigned / spent", MoneyFormatter.dollars(summary.assignedTotalCents)
                + " / " + MoneyFormatter.dollars(summary.totalSpentCents));
        addSecondaryButton("Switch / create budget month", this::showBudgetMonths);
        addButton("Combined Monthly Provision", this::showFunds);

        addSection("Budget groups");
        if (budgetDetail.groups.isEmpty()) {
            addStatusCard(
                    "No groups yet",
                    "Add a budget group to start organizing household spending.",
                    COLOR_SURFACE_ALT,
                    COLOR_PRIMARY_DARK
            );
        } else {
            for (BudgetGroup group : budgetDetail.groups) {
                addIconSection(group.name, categoryIcon(group.name));
                if (group.categories.isEmpty()) {
                    addBody("No categories in this group yet.");
                } else {
                    for (BudgetCategory category : group.categories) {
                        addCategoryCard(category);
                    }
                }
                addSecondaryButton("Rename " + group.name, () -> showGroupEditor(group));
                addSecondaryButton("Add category to " + group.name, () -> showCategoryEditor(null, group.id));
            }
        }
        addSecondaryButton("Add budget group", () -> showGroupEditor(null));
        addNav();
    }

    private void showCategoryDetail(int categoryId) {
        beginScreen("Category Detail");
        BudgetCategory category = BudgetScreenState.findCategory(categoryId, summary == null ? null : summary.categories);
        if (category == null) {
            addBody("Category not found in loaded budget.");
            addNav();
            return;
        }
        addMetric("Category", category.name);
        addMetric(category.reserveFundId == null ? "Planned" : "Monthly contribution plan", MoneyFormatter.dollars(category.plannedCents));
        addMetric("Spent", MoneyFormatter.dollars(category.spentCents));
        addMetric(category.reserveFundId == null ? "Remaining" : "Saved balance", MoneyFormatter.dollars(category.remainingCents));
        if (category.reserveFundId != null) {
            addBody("The saved balance carries forward. Planning a contribution does not set money aside.");
            addButton("Manage provision fund", () -> showFunds(category.reserveFundId));
        } else addButton("Rename / fund category", () -> showCategoryEditor(category, category.budgetGroupId));
        if (category.reserveFundId == null) addDangerButton("Archive category", () -> runMutation(
                "Archiving category...",
                () -> currentApi().updateCategory(category.id, category.name, category.plannedCents, true),
                () -> refreshData(this::showBudget)
        ));

        addSection("Assigned transactions");
        List<TransactionDetail> categoryTransactions = BudgetScreenState.transactionsForCategory(category.id, transactions);
        if (categoryTransactions.isEmpty()) {
            addBody("No transactions assigned to this category.");
        } else {
            for (TransactionDetail detail : categoryTransactions) {
                addTransactionButton(detail);
            }
        }
        addNav();
    }

    private void showFunds() { showFunds(null); }

    private void showFunds(Integer selectedFundId) {
        if (summary == null) {
            showBudget();
            return;
        }
        showLoading("Loading provision funds...");
        int requestedMonthId = budgetMonthId;
        executeForSession(() -> {
            try {
                ProvisionFunds loaded = currentApi().getProvisionFunds(requestedMonthId);
                postIfActive(() -> {
                    provisionFunds = loaded;
                    if (selectedFundId == null) renderFunds();
                    else renderFund(selectedFundId);
                });
            } catch (Exception exception) {
                postIfActive(() -> {
                    if (handleExpiredSession(exception)) return;
                    beginScreen("Provision Funds");
                    String message = exception instanceof ApiException && ((ApiException) exception).status == 404
                            ? "Provision funds are not available on this backend yet. Your regular budget is still available."
                            : userFacingError(exception);
                    addStatusCard("Funds could not be loaded", message, COLOR_WARNING_BG, COLOR_WARNING_TEXT);
                    addButton("Retry funds", () -> showFunds(selectedFundId));
                    addSecondaryButton("Back to monthly budget", this::showBudget);
                });
            }
        });
    }

    private void renderFunds() {
        beginScreen("Provision Funds");
        addHeroCard("Combined Monthly Provision", MoneyFormatter.dollars(provisionFunds.totalBalanceCents),
                "Saved for irregular expenses. Balances carry forward; the money stays in your bank account.");
        addFact("Budget month", DashboardText.budgetMonth(provisionFunds.month));
        addMetric("Planned contributions", MoneyFormatter.dollars(provisionFunds.totalPlannedCents));
        addMetric("Actually set aside this month", MoneyFormatter.dollars(provisionFunds.totalContributedCents));
        addMetric("Still to set aside", MoneyFormatter.dollars(provisionFunds.totalShortfallCents));
        addMetric("Spent this month", MoneyFormatter.dollars(provisionFunds.totalSpentCents));
        addBody("Assign purchases and refunds to the fund's budget category. A purchase uses its saved balance automatically.");
        addBody("Set-aside totals include releases back to everyday cash. Moves between funds are listed in fund activity.");
        for (String issue : provisionFunds.issues) addWarning(issue);
        addPendingFundAction();
        addSection("Your funds");
        if (provisionFunds.funds.isEmpty()) {
            addStatusCard("Give future expenses a place", "Add a fund with a monthly plan. Each fund starts with no money saved.",
                    COLOR_SURFACE_ALT, COLOR_PRIMARY_DARK);
        }
        for (ProvisionFunds.Fund fund : provisionFunds.funds) {
            LinearLayout card = addMetricCard(fund.name + (fund.archived ? " (archived)" : "") + "  \u203A", MoneyFormatter.dollars(fund.balanceCents),
                    "Saved · Set aside " + MoneyFormatter.dollars(fund.contributedThisMonthCents)
                            + " / planned " + MoneyFormatter.dollars(fund.monthlyPlanCents) + " this month\n"
                            + "Still to set aside " + MoneyFormatter.dollars(fund.monthlyShortfallCents)
                            + " · Spent " + MoneyFormatter.dollars(fund.spentThisMonthCents));
            makeCardAction(card, fund.name + ". Saved " + MoneyFormatter.dollars(fund.balanceCents)
                    + ". Open fund details.", () -> renderFund(fund.id));
        }
        addButton("Add a provision fund", () -> showFundEditor(null));
        addSecondaryButton("Back to monthly budget", this::showBudget);
        addNav();
    }

    private void renderFund(int fundId) {
        ProvisionFunds.Fund fund = provisionFunds == null ? null : provisionFunds.find(fundId);
        if (fund == null) { renderFunds(); return; }
        beginScreen("Fund Detail");
        addHeroCard(fund.name, MoneyFormatter.dollars(fund.balanceCents),
                "Saved balance · Held in " + fund.backingAccountName);
        addFact("Budget month", DashboardText.budgetMonth(provisionFunds.month));
        addMetric("Planned contribution", MoneyFormatter.dollars(fund.monthlyPlanCents));
        addMetric("Actually set aside", MoneyFormatter.dollars(fund.contributedThisMonthCents));
        addMetric("Still to set aside", MoneyFormatter.dollars(fund.monthlyShortfallCents));
        addMetric("Spent this month", MoneyFormatter.dollars(fund.spentThisMonthCents));
        for (String issue : provisionFunds.issues) addWarning(issue);
        if (fund.categoryId == null) addWarning("This fund has no category in the selected month. Edit its fund plan to add this month's contribution plan before assigning purchases.");
        boolean pending = addPendingFundAction();
        if (!pending) {
            if (!fund.archived && fund.categoryId != null) addButton("Set aside money", () -> showFundAction(fund, "contribution"));
            addSecondaryButton("Move between funds", () -> showFundAction(fund, "transfer"));
            addSecondaryButton("Release money", () -> showFundAction(fund, "release"));
        }
        addBody("Set aside earmarks cash already in your account. Release returns a reserve to everyday cash. To record an expense, categorize its transaction instead.");
        addSection("The plan");
        addFact("Annual allowance", MoneyFormatter.dollars(fund.annualTargetCents));
        if (!fund.timingNote.isEmpty()) addFact("Timing", fund.timingNote);
        for (ProvisionFunds.Component item : fund.breakdown) {
            addFact(item.name, MoneyFormatter.dollars(item.annualCents)
                    + (item.timingNote.isEmpty() ? "" : " · " + item.timingNote));
        }
        addSecondaryButton("Edit fund plan", () -> showFundEditor(fund));
        addSection("Fund activity");
        if (fund.entries.isEmpty()) addBody("No fund activity yet.");
        for (ProvisionFunds.Entry entry : fund.entries) {
            String title;
            switch (entry.kind) {
                case "contribution": title = "Set aside"; break;
                case "release": title = "Released"; break;
                case "transfer_in": title = "Moved in"; break;
                case "transfer_out": title = "Moved out"; break;
                case "expense": title = "Purchase"; break;
                case "refund": title = "Refund"; break;
                default: title = entry.kind.replace('_', ' ');
            }
            addMetricCard(title, MoneyFormatter.dollars(entry.amountCents), entry.occurredOn
                    + (entry.actorName.isEmpty() ? "" : " · " + entry.actorName)
                    + (entry.counterpartName.isEmpty() ? "" : " · " + entry.counterpartName)
                    + (entry.note.isEmpty() ? "" : "\n" + entry.note));
        }
        addSection("Purchases and refunds this month");
        List<TransactionDetail> purchases = fund.categoryId == null ? new ArrayList<>()
                : BudgetScreenState.transactionsForCategory(fund.categoryId, transactions);
        if (purchases.isEmpty()) addBody("No transactions assigned to this fund in the loaded month.");
        for (TransactionDetail purchase : purchases) addTransactionButton(purchase);
        addSecondaryButton("All provision funds", this::showFunds);
    }

    private EditText fundTextInput(String label, String value, boolean multiline) {
        EditText input = new EditText(this);
        input.setHint(label);
        input.setText(value);
        input.setSingleLine(!multiline);
        root.addView(input);
        return input;
    }

    private Spinner fundChoices(String label, List<String> choices, int selection) {
        addBody(label);
        Spinner spinner = new Spinner(this);
        spinner.setContentDescription(label);
        ArrayAdapter<String> adapter = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item, choices);
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        spinner.setAdapter(adapter);
        spinner.setSelection(selection);
        root.addView(spinner);
        return spinner;
    }

    private void showFundEditor(ProvisionFunds.Fund fund) {
        beginScreen(fund == null ? "Add Fund" : "Edit Fund");
        addBody("Monthly plans assign part of your budget. Only Set aside money creates a saved balance. New funds start at $0.");
        EditText name = fundTextInput("Fund name", fund == null ? "" : fund.name, false);
        ArrayList<CashAccount> backingAccounts = new ArrayList<>();
        ArrayList<String> labels = new ArrayList<>();
        labels.add("Choose the account holding the money...");
        for (CashAccount account : accounts) {
            if (account.includedInCashReality) {
                backingAccounts.add(account);
                labels.add(account.name + (account.mask.isEmpty() ? "" : " · " + account.mask));
            }
        }
        Spinner accountChoice = fund == null ? fundChoices("Backing account", labels, 0) : null;
        if (fund != null) addFact("Backing account", fund.backingAccountName);
        EditText monthly = moneyInput("Monthly contribution plan", fund == null ? 0 : fund.monthlyPlanCents);
        boolean editMonthlyPlan = fund == null || !fund.archived;
        monthly.setEnabled(editMonthlyPlan);
        if (!editMonthlyPlan) addBody("Restore the fund before changing its monthly contribution plan.");
        else if (fund != null && fund.categoryId == null) addBody("Saving adds this fund's contribution plan to the selected budget month.");
        EditText annual = moneyInput("Annual allowance (optional)", fund == null ? 0 : fund.annualTargetCents);
        EditText timing = fundTextInput("Timing or renewal notes (optional)", fund == null ? "" : fund.timingNote, true);
        addSection("Annual items (optional)");
        addBody("Use this breakdown for subscriptions or other items included in the fund's allowance.");
        LinearLayout components = new LinearLayout(this);
        components.setOrientation(LinearLayout.VERTICAL);
        root.addView(components);
        List<EditText[]> componentInputs = new ArrayList<>();
        if (fund != null) {
            for (ProvisionFunds.Component item : fund.breakdown) addFundComponentInputs(components, componentInputs, item);
        }
        addSecondaryButton("Add annual item", () -> addFundComponentInputs(components, componentInputs, null));
        addButton(fund == null ? "Create fund" : "Save plan", () -> {
            try {
                String cleaned = name.getText().toString().trim();
                if (cleaned.isEmpty()) throw new IllegalArgumentException("Enter a fund name.");
                if (fund == null && accountChoice.getSelectedItemPosition() == 0) {
                    throw new IllegalArgumentException("Choose the account holding this money.");
                }
                int monthlyCents = optionalFundMoney(monthly);
                int annualCents = optionalFundMoney(annual);
                JSONArray breakdown = new JSONArray();
                for (EditText[] row : componentInputs) {
                    String itemName = row[0].getText().toString().trim();
                    if (itemName.isEmpty()) throw new IllegalArgumentException("Name each annual item, or remove the empty item.");
                    breakdown.put(new JSONObject().put("name", itemName).put("annual_cents", optionalFundMoney(row[1]))
                            .put("timing_note", row[2].getText().toString().trim()));
                }
                JSONObject payload = new JSONObject().put("name", cleaned).put("monthly_plan_cents", monthlyCents)
                        .put("annual_target_cents", annualCents).put("timing_note", timing.getText().toString().trim())
                        .put("breakdown", breakdown);
                if (!editMonthlyPlan) payload.remove("monthly_plan_cents");
                if (fund == null) payload.put("backing_account_id", backingAccounts.get(accountChoice.getSelectedItemPosition() - 1).id);
                else payload.put("budget_month_id", budgetMonthId);
                runMutation("Saving fund plan...", () -> {
                    if (fund == null) currentApi().createProvisionFund(budgetMonthId, payload);
                    else currentApi().updateProvisionFund(fund.id, payload);
                }, () -> refreshData(() -> showFunds(fund == null ? null : fund.id)));
            } catch (Exception exception) { toast(userFacingError(exception)); }
        });
        addSecondaryButton("Cancel", () -> { if (fund == null) renderFunds(); else renderFund(fund.id); });
        if (fund != null) addSecondaryButton(fund.archived ? "Restore fund" : "Archive fund", () -> new AlertDialog.Builder(this)
                .setTitle(fund.archived ? "Restore this fund?" : "Archive this fund?")
                .setMessage(fund.archived ? "The fund will be available for new contributions and purchases again."
                        : "Existing history and saved money remain protected. This fund will no longer be available for new purchases or contributions.")
                .setNegativeButton("Cancel", null)
                .setPositiveButton(fund.archived ? "Restore" : "Archive", (dialog, which) -> runMutation("Updating fund...",
                        () -> currentApi().updateProvisionFund(fund.id, new JSONObject().put("budget_month_id", budgetMonthId).put("archived", !fund.archived)),
                        () -> refreshData(() -> showFunds(fund.id))))
                .show());
    }

    private int optionalFundMoney(EditText input) {
        String raw = input.getText().toString().trim();
        int value = raw.isEmpty() ? 0 : MoneyFormatter.parseDollarAmountToCents(raw);
        if (value < 0) throw new IllegalArgumentException("Amounts cannot be negative.");
        return value;
    }

    private void addFundComponentInputs(LinearLayout container, List<EditText[]> inputs, ProvisionFunds.Component item) {
        LinearLayout card = cardLayout(COLOR_SURFACE, COLOR_BORDER);
        EditText name = new EditText(this);
        name.setHint("Annual item name");
        name.setText(item == null ? "" : item.name);
        card.addView(name);
        EditText amount = new EditText(this);
        amount.setHint("Annual amount");
        amount.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL);
        amount.setText(item == null ? "" : MoneyFormatter.dollarsWithoutSymbol(item.annualCents));
        card.addView(amount);
        EditText timing = new EditText(this);
        timing.setHint("Timing or renewal date (optional)");
        timing.setText(item == null ? "" : item.timingNote);
        card.addView(timing);
        EditText[] fields = {name, amount, timing};
        inputs.add(fields);
        Button remove = new Button(this);
        remove.setText("Remove item");
        remove.setOnClickListener(view -> { inputs.remove(fields); container.removeView(card); });
        card.addView(remove);
        container.addView(card);
    }

    private void showFundAction(ProvisionFunds.Fund fund, String kind) {
        boolean transfer = "transfer".equals(kind);
        String title = transfer ? "Move Between Funds" : "release".equals(kind) ? "Release Money" : "Set Aside Money";
        beginScreen(title);
        addMetric(fund.name + " saved", MoneyFormatter.dollars(fund.balanceCents));
        addBody(transfer ? "Move existing saved money to another purpose. This does not make a bank transfer."
                : "release".equals(kind) ? "Return saved money to everyday cash. For a purchase, categorize its transaction instead."
                : "Reserve cash already held in " + fund.backingAccountName + ". This does not make a bank transfer or record an expense.");
        if ("contribution".equals(kind)) {
            addBody("We'll sync if needed for today, then check available cash and recorded upcoming bills. You can review transactions and plan next month later.");
            addBody("Unreviewed transactions can change fund balances when categorized. Bills not yet entered are not included in this check.");
        }
        List<ProvisionFunds.Fund> destinations = new ArrayList<>();
        List<String> names = new ArrayList<>();
        names.add("Choose a destination fund...");
        if (transfer) for (ProvisionFunds.Fund candidate : provisionFunds.funds) {
            if (candidate.id != fund.id && candidate.backingAccountId == fund.backingAccountId
                    && !candidate.archived && candidate.categoryId != null) {
                destinations.add(candidate);
                names.add(candidate.name);
            }
        }
        Spinner destination = transfer ? fundChoices("Move to", names, 0) : null;
        EditText amount = moneyInput("Amount", 0);
        EditText date = fundTextInput("Date YYYY-MM-DD", householdDate().toString(), false);
        EditText note = fundTextInput("Note (optional)", "", true);
        addButton(transfer ? "Confirm move" : "release".equals(kind) ? "Confirm release" : "Confirm set aside", () -> {
            if (fundActionRunning || hasPendingFundAction()) { toast("Resolve the pending fund request first."); return; }
            try {
                int cents = optionalFundMoney(amount);
                if (cents <= 0) throw new IllegalArgumentException("Enter an amount greater than zero.");
                String occurredOn = date.getText().toString().trim();
                if (!isIsoDate(occurredOn)) throw new IllegalArgumentException("Use YYYY-MM-DD for the date.");
                JSONObject payload = new JSONObject().put("budget_month_id", budgetMonthId).put("amount_cents", cents)
                        .put("occurred_on", occurredOn).put("note", note.getText().toString().trim());
                if (transfer) {
                    if (destination.getSelectedItemPosition() == 0) throw new IllegalArgumentException("Choose a destination fund.");
                    payload.put("target_fund_id", destinations.get(destination.getSelectedItemPosition() - 1).id);
                } else payload.put("kind", kind);
                PendingFundAction action = PendingFundAction.create(fund.id, transfer, payload);
                if (!preferences().edit().putString(pendingFundKey(), action.serialize()).commit()) {
                    throw new IllegalArgumentException("Could not save this request safely. Please retry.");
                }
                executeFundAction(action);
            } catch (Exception exception) { toast(userFacingError(exception)); }
        });
        addSecondaryButton("Cancel", () -> renderFund(fund.id));
    }

    private String pendingFundKey() {
        return (demoMode ? demoStore.scope() + ":" : "") + "pending_fund_action:" + baseUrl + ":" + householdId + ":" + currentUserId;
    }

    private boolean hasPendingFundAction() {
        return preferences().contains(pendingFundKey());
    }

    private boolean addPendingFundAction() {
        String saved = preferences().getString(pendingFundKey(), null);
        if (saved == null) return false;
        addStatusCard("A fund request needs confirmation",
                "A previous request may already have reached the server. Retry the same request to confirm its result safely before recording another movement.",
                COLOR_WARNING_BG, COLOR_WARNING_TEXT);
        try {
            PendingFundAction pending = PendingFundAction.restore(saved);
            JSONObject payload = pending.payload();
            addFact("Pending request", (pending.transfer ? "Move" : payload.optString("kind")) + " · "
                    + MoneyFormatter.dollars(payload.getInt("amount_cents")) + " · " + payload.optString("occurred_on"));
            addButton("Retry the same request", () -> executeFundAction(pending));
        } catch (Exception exception) {
            addWarning("The saved request cannot be read. Check fund history before making another contribution.");
        }
        return true;
    }

    private void executeFundAction(PendingFundAction action) {
        if (fundActionRunning) return;
        fundActionRunning = true;
        String storageKey = pendingFundKey();
        showLoading("Confirming fund movement...");
        executeForSession(() -> {
            try {
                currentApi().applyFundAction(action);
                preferences().edit().remove(storageKey).commit();
                postIfActive(() -> {
                    fundActionRunning = false;
                    toast("Fund movement confirmed.");
                    refreshData(() -> showFunds(action.fundId));
                });
            } catch (Exception exception) {
                // Validation responses have no effect; a lost response must retain the same request key.
                boolean rejected = exception instanceof ApiException && ((ApiException) exception).status >= 400
                        && ((ApiException) exception).status < 500 && ((ApiException) exception).status != 401
                        && ((ApiException) exception).status != 408 && ((ApiException) exception).status != 429;
                if (rejected) preferences().edit().remove(storageKey).commit();
                postIfActive(() -> {
                    fundActionRunning = false;
                    if (handleExpiredSession(exception)) return;
                    beginScreen("Fund Request");
                    addStatusCard(rejected ? "Request was not accepted" : "Request not yet confirmed",
                            userFacingError(exception), COLOR_WARNING_BG, COLOR_WARNING_TEXT);
                    if (!rejected) addButton("Retry the same request", () -> executeFundAction(action));
                    addSecondaryButton("Check fund history", () -> showFunds(action.fundId));
                });
            }
        });
    }

    private void showBudgetMonths() {
        beginScreen("Budget Months");
        addMetric("Current month", summary == null ? "-" : DashboardText.budgetMonth(summary.month));
        if (budgetMonths.isEmpty()) {
            addBody("No budget months returned by the backend.");
            addButton("Create starter budget month", this::showStarterBudget);
            addNav();
            return;
        }
        for (BudgetMonth month : budgetMonths) {
            addButton(
                    (month.active ? "Active  " : "") + DashboardText.budgetMonth(month.month),
                    () -> switchBudgetMonth(month.id, this::showBudget)
            );
        }
        addButton("Open next budget month", () -> navigateBudgetMonth(true, this::showBudgetMonths));
        addNav();
    }

    private void showGroupEditor(BudgetGroup group) {
        beginScreen(group == null ? "Add Budget Group" : "Edit Budget Group");
        EditText name = new EditText(this);
        name.setHint("Group name");
        name.setSingleLine(true);
        name.setText(group == null ? "" : group.name);
        root.addView(name);
        addButton(group == null ? "Add group" : "Save group", () -> {
            String cleaned = name.getText().toString().trim();
            if (cleaned.isEmpty()) {
                toast("Enter a group name.");
                return;
            }
            runMutation(
                    "Saving group...",
                    () -> {
                        if (group == null) {
                            currentApi().createBudgetGroup(budgetMonthId, cleaned);
                        } else {
                            currentApi().updateBudgetGroup(group.id, cleaned, false);
                        }
                    },
                    () -> refreshData(this::showBudget)
            );
        });
        addNav();
    }

    private void showCategoryEditor(BudgetCategory category, int groupId) {
        beginScreen(category == null ? "Add Category" : "Edit Category");
        EditText name = new EditText(this);
        name.setHint("Category name");
        name.setSingleLine(true);
        name.setText(category == null ? "" : category.name);
        root.addView(name);
        EditText planned = new EditText(this);
        planned.setHint("Planned amount, e.g. 250.00");
        planned.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL);
        planned.setText(category == null ? "" : MoneyFormatter.dollarsWithoutSymbol(category.plannedCents));
        root.addView(planned);
        addButton(category == null ? "Add category" : "Save category", () -> {
            String cleaned = name.getText().toString().trim();
            if (cleaned.isEmpty()) {
                toast("Enter a category name.");
                return;
            }
            int plannedCents;
            try {
                plannedCents = MoneyFormatter.parseDollarAmountToCents(planned.getText().toString());
            } catch (NumberFormatException exception) {
                toast("Enter a valid planned amount.");
                return;
            }
            if (plannedCents < 0) {
                toast("Planned amount cannot be negative.");
                return;
            }
            runMutation(
                    "Saving category...",
                    () -> {
                        if (category == null) {
                            currentApi().createCategory(groupId, cleaned, plannedCents);
                        } else {
                            currentApi().updateCategory(category.id, cleaned, plannedCents, false);
                        }
                    },
                    () -> refreshData(this::showBudget)
            );
        });
        addNav();
    }

    private void showIncomePlanning() {
        beginScreen("Income Planning");
        if (summary != null) {
            addMetric("Planned income", MoneyFormatter.dollars(summary.plannedIncomeTotalCents));
            addMetric("Assigned", MoneyFormatter.dollars(summary.assignedTotalCents));
            addMetric("Remaining to assign", MoneyFormatter.dollars(summary.remainingToAssignCents));
        }
        if (budgetDetail == null || budgetDetail.income.isEmpty()) {
            addBody("No planned income yet.");
        } else {
            for (PlannedIncome income : budgetDetail.income) {
                addBody(income.name
                        + " | " + income.kind
                        + " | planned " + MoneyFormatter.dollars(income.plannedCents)
                        + " | received " + MoneyFormatter.dollars(income.receivedCents));
                addButton("Edit " + income.name, () -> showIncomeEditor(income));
                addDangerButton("Remove " + income.name, () -> runMutation(
                        "Removing income...",
                        () -> currentApi().deleteIncome(income.id),
                        () -> refreshData(this::showIncomePlanning)
                ));
            }
        }
        addButton("Add income", () -> showIncomeEditor(null));
        addNav();
    }

    private void showIncomeEditor(PlannedIncome income) {
        beginScreen(income == null ? "Add Income" : "Edit Income");
        EditText name = new EditText(this);
        name.setHint("Income name");
        name.setSingleLine(true);
        name.setText(income == null ? "" : income.name);
        root.addView(name);
        Spinner kind = new Spinner(this);
        ArrayAdapter<String> adapter = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item, new String[]{"main", "sporadic"});
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        kind.setAdapter(adapter);
        if (income != null && "sporadic".equals(income.kind)) {
            kind.setSelection(1);
        }
        root.addView(kind);
        EditText planned = moneyInput("Planned amount", income == null ? 0 : income.plannedCents);
        EditText received = moneyInput("Received amount", income == null ? 0 : income.receivedCents);
        if (income != null && income.linkedReceivedCents > 0) addBody("Includes "
                + MoneyFormatter.dollars(income.linkedReceivedCents) + " from linked deposits. To remove one, unlink it from Transaction Detail.");
        addButton(income == null ? "Add income" : "Save income", () -> {
            String cleaned = name.getText().toString().trim();
            if (cleaned.isEmpty()) {
                toast("Enter an income name.");
                return;
            }
            int plannedCents;
            int receivedCents;
            try {
                plannedCents = MoneyFormatter.parseDollarAmountToCents(planned.getText().toString());
                receivedCents = MoneyFormatter.parseDollarAmountToCents(received.getText().toString());
            } catch (NumberFormatException exception) {
                toast("Enter valid amounts.");
                return;
            }
            String selectedKind = kind.getSelectedItem().toString();
            if (plannedCents < 0 || receivedCents < 0) {
                toast("Income amounts cannot be negative.");
                return;
            }
            runMutation(
                    "Saving income...",
                    () -> {
                        if (income == null) {
                            currentApi().createIncome(budgetMonthId, cleaned, selectedKind, plannedCents, receivedCents);
                        } else {
                            currentApi().updateIncome(income.id, cleaned, selectedKind, plannedCents, receivedCents);
                        }
                    },
                    () -> refreshData(this::showIncomePlanning)
            );
        });
        addNav();
    }

    private void showBillsAndPaydays() {
        beginScreen("Bills and Paydays");
        if (summary != null && summary.forecastAvailable) {
            addMetric("Bills before next payday", MoneyFormatter.dollars(summary.billsBeforePaydayCents));
            addMetric(summary.reservedCashCents == null ? "Cash after bills" : "Cash after bills and reserves",
                    MoneyFormatter.dollars(summary.cashAfterBillsCents));
            addMetric("Next payday", summary.nextPayday);
            addMetric("Days until payday", Integer.toString(summary.daysUntilPayday));
        } else if (summary != null) {
            addWarning("Add an upcoming payday to calculate bills and cash remaining before payday.");
        }
        addSection("Expected bills");
        if (budgetDetail == null || budgetDetail.expectedBills.isEmpty()) {
            addBody("No expected bills yet.");
        } else {
            for (int i = 0; i < budgetDetail.expectedBills.size(); i++) {
                ExpectedBill bill = budgetDetail.expectedBills.get(i);
                if (i > 0) addBillPaydayDivider();
                addBody(bill.name).setTypeface(Typeface.DEFAULT_BOLD);
                addBody(MoneyFormatter.dollars(bill.amountCents) + " · due " + bill.dueOn + (bill.paid ? " · paid" : ""));
                addBillPaydayActions(bill.name, () -> showBillEditor(bill), () -> runMutation(
                        "Deleting bill...",
                        () -> currentApi().deleteExpectedBill(bill.id),
                        () -> refreshData(this::showBillsAndPaydays)
                ));
            }
        }
        addButton("Add bill", () -> showBillEditor(null));
        addSection("Paydays");
        addSecondaryButton("Manage payday schedules", this::showPaydaySchedules);
        if (budgetDetail != null && !budgetDetail.scheduledPaydays.isEmpty()) {
            addBody("Upcoming from your schedules");
            for (int i = 0; i < budgetDetail.scheduledPaydays.size(); i++) {
                PaydaySchedule.Occurrence payday = budgetDetail.scheduledPaydays.get(i);
                if (i > 0) addBillPaydayDivider();
                addBody(payday.date).setTypeface(Typeface.DEFAULT_BOLD);
                addBody(payday.name + (payday.date.equals(payday.original) ? "" : " · moved from " + payday.original));
            }
        }
        if (budgetDetail != null && !budgetDetail.paydays.isEmpty()) {
            addSection("One-time paydays");
            for (int i = 0; i < budgetDetail.paydays.size(); i++) {
                Payday payday = budgetDetail.paydays.get(i);
                if (i > 0) addBillPaydayDivider();
                addBody(payday.paydayDate).setTypeface(Typeface.DEFAULT_BOLD);
                addBillPaydayActions("payday on " + payday.paydayDate, () -> showPaydayEditor(payday), () -> runMutation(
                        "Deleting payday...",
                        () -> currentApi().deletePayday(payday.id),
                        () -> refreshData(this::showBillsAndPaydays)
                ));
            }
        }
        addButton("Add one-time payday", () -> showPaydayEditor(null));
        addNav();
    }

    private void addBillPaydayDivider() {
        View divider = new View(this);
        divider.setBackgroundColor(COLOR_BORDER);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1));
        params.setMargins(0, dp(12), 0, dp(12));
        root.addView(divider, params);
    }

    private void addBillPaydayActions(String item, Runnable edit, Runnable delete) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        Button editButton = styledButton("Edit", COLOR_SURFACE_ALT, COLOR_PRIMARY_DARK, edit);
        Button deleteButton = styledButton("Delete", COLOR_DANGER_BG, COLOR_DANGER_TEXT, () ->
                new AlertDialog.Builder(this).setTitle("Delete " + item + "?")
                        .setMessage("This entry will be removed from the household plan.")
                        .setNegativeButton("Cancel", null)
                        .setPositiveButton("Delete", (dialog, which) -> delete.run())
                        .show());
        editButton.setContentDescription("Edit " + item);
        deleteButton.setContentDescription("Delete " + item);
        LinearLayout.LayoutParams editParams = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1);
        editParams.setMarginEnd(dp(8));
        row.addView(editButton, editParams);
        row.addView(deleteButton, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        root.addView(row);
    }

    private void showBillEditor(ExpectedBill bill) {
        if (summary == null || summary.reservedCashCents == null) { renderBillEditor(bill, null); return; }
        showLoading("Loading bill funding options...");
        executeForSession(() -> {
            try {
                ProvisionFunds funds = currentApi().getProvisionFunds(requestMonthId());
                postIfActive(() -> renderBillEditor(bill, funds));
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not load bill funding options", exception));
            }
        });
    }

    private void renderBillEditor(ExpectedBill bill, ProvisionFunds funds) {
        beginScreen(bill == null ? "Add Bill" : "Edit Bill");
        EditText name = new EditText(this);
        name.setHint("Bill name");
        name.setSingleLine(true);
        name.setText(bill == null ? "" : bill.name);
        root.addView(name);
        EditText amount = moneyInput("Amount", bill == null ? 0 : bill.amountCents);
        EditText dueOn = new EditText(this);
        dueOn.setHint("Due date YYYY-MM-DD");
        dueOn.setSingleLine(true);
        dueOn.setText(bill == null ? "" : bill.dueOn);
        root.addView(dueOn);
        CheckBox paid = new CheckBox(this);
        paid.setText("Paid");
        paid.setChecked(bill != null && bill.paid);
        root.addView(paid);
        List<Integer> fundIds = new ArrayList<>();
        List<String> fundNames = new ArrayList<>();
        fundIds.add(null);
        fundNames.add("Everyday cash (no provision fund)");
        int selectedFundIndex = 0;
        if (funds != null) {
            for (ProvisionFunds.Fund fund : funds.funds) {
                if (fund.archived && (bill == null || bill.reserveFundId == null || bill.reserveFundId != fund.id)) continue;
                fundIds.add(fund.id);
                fundNames.add(fund.name);
                if (bill != null && bill.reserveFundId != null && bill.reserveFundId == fund.id) selectedFundIndex = fundIds.size() - 1;
            }
            if (bill != null && bill.reserveFundId != null && selectedFundIndex == 0) {
                fundIds.add(bill.reserveFundId);
                fundNames.add("Currently linked fund (unavailable)");
                selectedFundIndex = fundIds.size() - 1;
            }
        }
        Spinner billFund = funds == null ? null : fundChoices("Money reserved for this bill", fundNames, selectedFundIndex);
        if (funds != null) addBody("Link a bill to its provision fund so the same money is not held twice in your cash cushion. Categorize the purchase when it arrives.");
        List<Integer> categoryIds = new ArrayList<>();
        List<String> categoryNames = new ArrayList<>();
        categoryIds.add(null);
        categoryNames.add("No linked budget category");
        Integer currentCategoryId = bill == null ? null : bill.budgetCategoryId;
        int selectedCategoryIndex = 0;
        if (summary != null) {
            for (BudgetCategory category : BudgetScreenState.sortedCategoryChoices(summary.categories)) {
                if (category.reserveFundId != null) continue;
                if (budgetDetail != null && budgetDetail.expectedBills.stream().anyMatch(other ->
                        (bill == null || other.id != bill.id) && Objects.equals(other.budgetCategoryId, category.id))) continue;
                categoryIds.add(category.id);
                categoryNames.add(category.name);
                if (Objects.equals(currentCategoryId, category.id)) selectedCategoryIndex = categoryIds.size() - 1;
            }
        }
        if (currentCategoryId != null && selectedCategoryIndex == 0) {
            categoryIds.add(currentCategoryId);
            categoryNames.add("Currently linked category (unavailable)");
            selectedCategoryIndex = categoryIds.size() - 1;
        }
        Spinner billCategory = fundChoices("Dedicated budget category", categoryNames, selectedCategoryIndex);
        addBody("Link the budget line used only for this bill to get a prompt when the posted payment differs.");
        addButton(bill == null ? "Add bill" : "Save bill", () -> {
            String cleaned = name.getText().toString().trim();
            String due = dueOn.getText().toString().trim();
            if (cleaned.isEmpty() || due.isEmpty()) {
                toast("Enter a bill name and due date.");
                return;
            }
            if (!isIsoDate(due)) {
                toast("Due date must use YYYY-MM-DD.");
                return;
            }
            int amountCents;
            try {
                amountCents = MoneyFormatter.parseDollarAmountToCents(amount.getText().toString());
            } catch (NumberFormatException exception) {
                toast("Enter a valid bill amount.");
                return;
            }
            if (amountCents < 0) {
                toast("Bill amount cannot be negative.");
                return;
            }
            final boolean isPaid = paid.isChecked();
            final Integer reserveFundId = billFund == null ? (bill == null ? null : bill.reserveFundId)
                    : fundIds.get(billFund.getSelectedItemPosition());
            Integer categoryId = categoryIds.get(billCategory.getSelectedItemPosition());
            if (reserveFundId != null && categoryId != null) {
                toast("Choose either a budget category or a Provision Fund for this bill.");
                return;
            }
            runMutation(
                    "Saving bill...",
                    () -> {
                        if (bill == null) {
                            currentApi().createExpectedBill(budgetMonthId, cleaned, amountCents, due, isPaid, reserveFundId, categoryId);
                        } else {
                            currentApi().updateExpectedBill(bill.id, cleaned, amountCents, due, isPaid, reserveFundId,
                                    billFund != null && !Objects.equals(bill.reserveFundId, reserveFundId),
                                    categoryId, !Objects.equals(currentCategoryId, categoryId));
                        }
                    },
                    () -> refreshData(this::showBillsAndPaydays)
            );
        });
        addNav();
    }

    private void showPaydayEditor(Payday payday) {
        beginScreen(payday == null ? "Add One-Time Payday" : "Edit One-Time Payday");
        EditText paydayDate = new EditText(this);
        paydayDate.setHint("Payday YYYY-MM-DD");
        paydayDate.setSingleLine(true);
        paydayDate.setText(payday == null ? "" : payday.paydayDate);
        root.addView(paydayDate);
        addButton(payday == null ? "Add one-time payday" : "Save payday", () -> {
            String cleaned = paydayDate.getText().toString().trim();
            if (!isIsoDate(cleaned)) {
                toast("Payday must use YYYY-MM-DD.");
                return;
            }
            runMutation(
                    "Saving payday...",
                    () -> {
                        if (payday == null) {
                            currentApi().createPayday(householdId, cleaned);
                        } else {
                            currentApi().updatePayday(payday.id, cleaned);
                        }
                    },
                    () -> refreshData(this::showBillsAndPaydays)
            );
        });
        addNav();
    }

    private void showPaydaySchedules() {
        showLoading("Loading household payday schedules...");
        executeForSession(() -> {
            try {
                JSONObject result = currentApi().getPaydaySchedules();
                postIfActive(() -> renderPaydaySchedules(result));
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not load payday schedules", exception));
            }
        });
    }

    private void renderPaydaySchedules(JSONObject result) {
        beginScreen("Payday Schedules");
        addBody("Schedules are shared by your household. The cash forecast uses the earliest upcoming payday.");
        addBody("One-time paydays still count. You can review those in Bills and Paydays.");
        String today = result.optString("today");
        JSONArray schedules = result.optJSONArray("schedules");
        if (schedules == null || schedules.length() == 0) addBody("No recurring paydays yet.");
        if (schedules != null) {
            for (int i = 0; i < schedules.length(); i++) {
                PaydaySchedule schedule = new PaydaySchedule(schedules.optJSONObject(i));
                addSection(schedule.name);
                addBody(schedule.description());
                addSecondaryButton("Edit " + schedule.name, () -> showPaydayScheduleEditor(schedule));
                addDangerButton("Remove schedule " + schedule.name, () -> runMutation("Removing payday schedule...",
                        () -> currentApi().deletePaydaySchedule(schedule.id), this::showPaydaySchedules));
            }
        }
        addButton("Add payday schedule", () -> showPaydayScheduleEditor(null));
        List<PaydaySchedule.Occurrence> upcoming = PaydaySchedule.occurrences(result.optJSONArray("upcoming_paydays"));
        if (!upcoming.isEmpty()) {
            addSection("Upcoming scheduled paydays");
            for (PaydaySchedule.Occurrence payday : upcoming) {
                addBody(payday.description());
                addSecondaryButton("Move " + payday.name + " on " + payday.date,
                        () -> showScheduledPaydayMove(payday));
                if (!payday.date.equals(payday.original) && payday.original.compareTo(today) >= 0) {
                    addSecondaryButton("Restore " + payday.original, () -> saveScheduledPaydayMove(payday, null));
                }
            }
        }
        addSecondaryButton("Bills and Paydays", () -> refreshData(this::showBillsAndPaydays));
        addSecondaryButton("Accounts / Settings", this::showSettings);
        addSecondaryButton("Dashboard", () -> refreshData(this::showDashboard));
    }

    private void showPaydayScheduleEditor(PaydaySchedule schedule) {
        beginScreen(schedule == null ? "Add Payday Schedule" : "Edit Payday Schedule");
        EditText name = fundTextInput("Schedule name", schedule == null ? "" : schedule.name, false);
        PaydaySchedule.Frequency[] frequencies = PaydaySchedule.Frequency.values();
        Spinner frequency = paydayChoice("Payday frequency", frequencies);
        frequency.setSelection(schedule == null ? 0 : schedule.frequency.ordinal());
        TextView dateHelp = addBody("");
        EditText startsOn = fundTextInput("YYYY-MM-DD", schedule == null ? "" : schedule.startsOn, false);
        TextView daysHelp = addBody("");
        Spinner monthlyDay = paydayDayChoice("Monthly payday", schedule == null ? 15 : schedule.dayOne);
        Spinner firstDay = paydayDayChoice("First payday day", schedule == null ? 15 : schedule.dayOne);
        Spinner secondDay = paydayDayChoice("Second payday day", schedule == null ? 0 : schedule.dayTwo);
        TextView shortMonth = addBody("The 29th, 30th or 31st falls on the last day in shorter months.");
        Runnable refreshFields = () -> {
            PaydaySchedule.Frequency selected = (PaydaySchedule.Frequency) frequency.getSelectedItem();
            boolean monthly = selected == PaydaySchedule.Frequency.MONTHLY;
            boolean twice = selected == PaydaySchedule.Frequency.TWICE_MONTHLY;
            dateHelp.setText(monthly || twice ? "Schedule starts on" : "A known payday to start the schedule");
            daysHelp.setText(twice ? "Choose two days of the month" : "Monthly payday");
            daysHelp.setVisibility(monthly || twice ? View.VISIBLE : View.GONE);
            monthlyDay.setVisibility(monthly ? View.VISIBLE : View.GONE);
            shortMonth.setVisibility(monthly || twice ? View.VISIBLE : View.GONE);
            firstDay.setVisibility(twice ? View.VISIBLE : View.GONE);
            secondDay.setVisibility(twice ? View.VISIBLE : View.GONE);
        };
        frequency.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                refreshFields.run();
            }
            @Override public void onNothingSelected(AdapterView<?> parent) { }
        });
        refreshFields.run();
        if (schedule != null) addBody("Editing the schedule removes moves for dates that no longer belong to it.");
        addButton("Save schedule", () -> {
            String enteredName = name.getText().toString().trim();
            String start = startsOn.getText().toString().trim();
            PaydaySchedule.Frequency selected = (PaydaySchedule.Frequency) frequency.getSelectedItem();
            if (enteredName.isEmpty() || enteredName.length() > 80 || !isIsoDate(start)) {
                toast("Enter a name of up to 80 characters and a date in YYYY-MM-DD.");
                return;
            }
            boolean twice = selected == PaydaySchedule.Frequency.TWICE_MONTHLY;
            Integer dayOne = null;
            Integer dayTwo = twice ? secondDay.getSelectedItemPosition() : null;
            if (twice) {
                dayOne = firstDay.getSelectedItemPosition();
                if (paydayInShortestMonth(dayOne) == paydayInShortestMonth(dayTwo)) {
                    toast("Choose two days that never overlap, including in February.");
                    return;
                }
            } else if (selected == PaydaySchedule.Frequency.MONTHLY) {
                dayOne = monthlyDay.getSelectedItemPosition();
            }
            Integer first = dayOne;
            runMutation("Saving payday schedule...",
                    () -> currentApi().savePaydaySchedule(schedule == null ? 0 : schedule.id,
                            enteredName, selected.key, start, first, dayTwo), this::showPaydaySchedules);
        });
        addSecondaryButton("Cancel", this::showPaydaySchedules);
    }

    private Spinner paydayChoice(String label, Object[] values) {
        Spinner spinner = new Spinner(this);
        spinner.setContentDescription(label);
        ArrayAdapter<Object> adapter = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item, values);
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        spinner.setAdapter(adapter);
        root.addView(spinner);
        return spinner;
    }

    private Spinner paydayDayChoice(String label, int selected) {
        String[] days = new String[32];
        for (int day = 0; day < days.length; day++) days[day] = PaydaySchedule.dayLabel(day);
        Spinner spinner = paydayChoice(label, days);
        spinner.setSelection(selected);
        return spinner;
    }

    private static int paydayInShortestMonth(int day) {
        return day == 0 ? 28 : Math.min(day, 28);
    }

    private void showScheduledPaydayMove(PaydaySchedule.Occurrence payday) {
        beginScreen("Move One Payday");
        addBody(payday.description() + ". Other paydays on this schedule keep their dates.");
        EditText date = fundTextInput("New payday YYYY-MM-DD", payday.date, false);
        addButton("Save new date", () -> {
            String movedTo = date.getText().toString().trim();
            if (!isIsoDate(movedTo)) {
                toast("Payday must use YYYY-MM-DD.");
                return;
            }
            saveScheduledPaydayMove(payday, movedTo);
        });
        addSecondaryButton("Cancel", this::showPaydaySchedules);
    }

    private void saveScheduledPaydayMove(PaydaySchedule.Occurrence payday, String movedTo) {
        runMutation("Updating payday...",
                () -> currentApi().moveScheduledPayday(payday.scheduleId, payday.original, movedTo),
                this::showPaydaySchedules);
    }

    private void showTransactions(boolean reviewOnly) {
        reviewingQueue = reviewOnly;
        beginScreen(reviewOnly ? "Transaction Review" : "Transactions");
        List<TransactionDetail> source = reviewOnly ? reviewQueue : transactions;
        if (reviewOnly && source.stream().anyMatch(TransactionReviewState::canAssignTogether)) {
            addButton(TRANSACTION_SELECTION_TITLE, this::showTransactionSelection);
        }
        addSecondaryButton("Merchant rules", this::showMerchantRules);
        if (reviewOnly) {
            recordReviewClearStreakIfCleared();
            if (reviewQueue.isEmpty()) addAllCaughtUpCard(null);
            else addProgressCard(
                    "Review queue",
                    reviewProgressValue(),
                    reviewProgressPercent(),
                    reviewProgressDetail()
            );
        }
        if (source.isEmpty()) {
            if (!reviewOnly) addStatusCard(
                    "No transactions yet",
                    "Your transactions will appear here after they are added or synced.",
                    COLOR_SUCCESS_BG,
                    COLOR_SUCCESS_TEXT
            );
        } else {
            for (TransactionDetail detail : source) {
                addTransactionButton(detail);
            }
        }
        addNav();
    }

    private void showTransactionSelection() {
        reviewingQueue = true;
        beginScreen(TRANSACTION_SELECTION_TITLE);
        addBody("Choose spending transactions for the same category. Refunds and splits are reviewed individually.");
        List<TransactionDetail> selected = new ArrayList<>();
        LinearLayout footer = new LinearLayout(this);
        footer.setOrientation(LinearLayout.HORIZONTAL);
        footer.setPadding(dp(14), dp(8), dp(14), dp(8));
        footer.setBackgroundColor(COLOR_BACKGROUND);
        Button cancel = selectionAction("Cancel", false);
        cancel.setOnClickListener(view -> showTransactions(true));
        footer.addView(cancel);
        Button choose = selectionAction("Assign selected (0)", true);
        choose.setEnabled(false);
        choose.setOnClickListener(view -> showSelectedCategoryDialog(new ArrayList<>(selected)));
        footer.addView(choose);
        for (TransactionDetail detail : reviewQueue) {
            if (!TransactionReviewState.canAssignTogether(detail)) continue;
            CheckBox row = new CheckBox(this);
            row.setText(detail.transaction.displayName() + "\n"
                    + MoneyFormatter.dollars(detail.transaction.amountCents) + " | " + detail.transaction.occurredOn
                    + "\n" + detail.transaction.accountName + " | " + transactionStatusLabel(detail));
            row.setPadding(dp(12), dp(12), dp(12), dp(12));
            row.setMinHeight(dp(80));
            row.setBackground(rounded(COLOR_SURFACE, COLOR_BORDER, 14));
            row.setOnCheckedChangeListener((button, checked) -> {
                if (checked) selected.add(detail); else selected.remove(detail);
                choose.setText("Assign selected (" + selected.size() + ")");
                choose.setEnabled(!selected.isEmpty());
                row.setBackground(rounded(checked ? COLOR_SURFACE_ALT : COLOR_SURFACE,
                        checked ? COLOR_PRIMARY : COLOR_BORDER, 14));
            });
            root.addView(row);
        }
        // Keep the action within reach while the list scrolls.
        ScrollView scroll = (ScrollView) root.getParent();
        ((ViewGroup) scroll.getParent()).removeView(scroll);
        scroll.setOnApplyWindowInsetsListener(null);
        scroll.setPadding(0, 0, 0, 0);
        LinearLayout screen = new LinearLayout(this);
        screen.setOrientation(LinearLayout.VERTICAL);
        screen.setBackgroundColor(COLOR_BACKGROUND);
        screen.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        screen.addView(scroll, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        screen.addView(footer);
        setContentView(screen);
        screen.requestApplyInsets();
    }

    private Button selectionAction(String text, boolean primary) {
        Button button = new Button(this);
        button.setText(text);
        button.setAllCaps(false);
        button.setTextSize(15);
        button.setMinHeight(dp(52));
        button.setTextColor(primary ? COLOR_SURFACE : COLOR_PRIMARY_DARK);
        button.setBackgroundTintList(new ColorStateList(
                new int[][]{new int[]{-android.R.attr.state_enabled}, new int[]{}},
                new int[]{COLOR_BORDER, primary ? COLOR_PRIMARY : COLOR_SURFACE}));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT,
                primary ? 2 : 1);
        params.setMargins(dp(4), 0, dp(4), 0);
        button.setLayoutParams(params);
        return button;
    }

    private void showSelectedCategoryDialog(List<TransactionDetail> selected) {
        if (selected.isEmpty()) return;
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(20), dp(8), dp(20), dp(8));
        long total = 0;
        for (TransactionDetail detail : selected) total -= (long) detail.transaction.amountCents;
        content.addView(mutedText(MoneyFormatter.dollars(total) + " in spending. Assigning also marks these transactions reviewed."));
        Spinner category = categorySpinner();
        category.setMinimumHeight(dp(54));
        content.addView(category);
        AlertDialog dialog = new AlertDialog.Builder(this)
                .setTitle("Assign " + selected.size() + " transaction" + (selected.size() == 1 ? "" : "s"))
                .setView(content)
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Assign selected", null)
                .create();
        dialog.setOnShowListener(ignored -> {
            Button assign = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
            assign.setEnabled(false);
            category.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
                @Override
                public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                    assign.setEnabled(selectedCategory(category) != null);
                }
                @Override
                public void onNothingSelected(AdapterView<?> parent) { assign.setEnabled(false); }
            });
            assign.setOnClickListener(view -> {
                BudgetCategory choice = selectedCategory(category);
                if (choice == null) return;
                dialog.dismiss();
                assignSelectedTransactions(selected, choice);
            });
        });
        dialog.show();
    }

    private void assignSelectedTransactions(List<TransactionDetail> selected, BudgetCategory category) {
        FamilyFinanceApi assignmentApi = api;
        String markerKey = uncertainWritesKey();
        String requestId = UUID.randomUUID().toString();
        Set<String> pending = new HashSet<>(preferences().getStringSet(markerKey, new HashSet<>()));
        pending.add(requestId);
        if (!preferences().edit().putStringSet(markerKey, pending).commit()) {
            toast("Could not safely record this update. Please retry.");
            return;
        }
        boolean hadPending = selected.stream().anyMatch(chosen -> reviewQueue.stream()
                .anyMatch(queued -> queued.transaction.id == chosen.transaction.id));
        showLoading("Assigning " + selected.size() + " transactions...");
        executeForSession(() -> {
            SelectedCategoryAssigner.Result result = SelectedCategoryAssigner.assign(selected, category.id,
                    new SelectedCategoryAssigner.Gateway() {
                        private void ensureActive() throws ApiException {
                            if (destroyed || Thread.currentThread().isInterrupted()) {
                                throw new ApiException("Assignment interrupted. Reload to check the saved transactions.");
                            }
                        }
                        @Override
                        public TransactionDetail load(int id) throws Exception {
                            ensureActive();
                            return assignmentApi.getTransaction(id);
                        }
                        @Override
                        public void assignAndReview(int id, int categoryId) throws Exception {
                            ensureActive();
                            assignmentApi.assignCategory(id, categoryId, true);
                        }
                    });
            if (result.error == null) clearWriteMarker(markerKey, requestId);
            postIfActive(() -> {
                String saved = result.confirmed + " transaction" + (result.confirmed == 1 ? "" : "s")
                        + " assigned to " + category.name + " and reviewed.";
                if (result.error == null && !result.changed) {
                    refreshData(() -> {
                        showTransactions(true);
                        showReviewReward(CelebrationPolicy.reviewReward(
                                result.confirmed == selected.size(), hadPending, reviewQueue.isEmpty(), true), saved);
                    });
                } else if (result.error != null && handleExpiredSession(result.error)) {
                    toast(saved + " Log in again to check the remaining transactions.");
                } else {
                    beginScreen("Assignment stopped");
                    addBody(saved);
                    addBody(result.changed
                            ? "A selected transaction changed since you selected it. Reload the review queue before continuing."
                            : "The remaining saves could not be confirmed. Reload to see what was saved before trying again.");
                    addButton("Reload review queue", () -> refreshData(() -> showTransactions(true)));
                }
            });
        });
    }

    private void showTransactionDetail(int transactionId) {
        showTransactionDetail(transactionId, () -> {});
    }

    private void showTransactionDetail(int transactionId, Runnable afterRender) {
        showLoading("Loading transaction...");
        executeForSession(() -> {
            try {
                TransactionDetail loaded = currentApi().getTransaction(transactionId);
                postIfActive(() -> {
                    if (loaded.budgetMonthId > 0 && loaded.budgetMonthId != budgetMonthId) {
                        saveConnectionPreferences(baseUrl, loaded.budgetMonthId);
                        refreshData(() -> { renderTransactionDetail(loaded); afterRender.run(); });
                    } else {
                        renderTransactionDetail(loaded);
                        afterRender.run();
                    }
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not load transaction", exception));
            }
        });
    }

    private void renderTransactionDetail(TransactionDetail detail) {
        beginScreen("Transaction Detail");
        addHeroCard(detail.transaction.displayName(), MoneyFormatter.dollars(detail.transaction.amountCents),
                detail.transaction.occurredOn + " · " + blankAsDash(detail.transaction.accountName));
        addFact("Status", transactionStatusLabel(detail) + (detail.transaction.pending ? " · pending" : ""));
        addFact("Budget month", DashboardText.budgetMonth(detail.budgetMonth.isEmpty() ? summary.month : detail.budgetMonth));
        addSecondaryButton("Move to another month", () -> showTransactionMonthPicker(detail));
        if (detail.transaction.amountCents < 0 || detail.finalCategoryId != null) {
            addFact("Current category", detail.isSplit() ? "Split across categories" : describeCategory(detail.finalCategoryId));
            addFact("Suggestion", describeSuggestion(detail));
        }
        if (!detail.transaction.name.equals(detail.transaction.displayName())) {
            addFact("Imported name", detail.transaction.name);
        }
        if (detail.transaction.categoryHint != null && !detail.transaction.categoryHint.isEmpty()) {
            addFact("Import hint", detail.transaction.categoryHint);
        }
        addBudgetImpact(detail);
        if (detail.transaction.ignored) {
            addBody("Unignore this transaction before applying it to your budget.");
            addButton("Unignore transaction", () -> runMutation(
                    "Updating ignored state...",
                    () -> currentApi().setIgnored(detail.transaction.id, false, "Unignored in Android"),
                    () -> afterTransactionSaved(detail.transaction.id)
            ));
            addNav();
            return;
        }
        if (detail.transaction.amountCents > 0) {
            if (detail.incomeId != null) addFact("Applied to income", detail.incomeName);
            if (detail.transaction.pending) {
                addBody("This deposit is pending. Apply it to income or a refund after it posts.");
            } else {
                addButton(detail.incomeId == null ? "Apply to income" : "Change income", () -> showDepositIncomePicker(detail));
                if (detail.incomeId != null) addSecondaryButton("Unlink from income", () -> runMutation(
                        "Unlinking deposit...", () -> currentApi().unlinkTransactionIncome(detail.transaction.id),
                        () -> afterTransactionSaved(detail.transaction.id)));
                addSecondaryButton("Apply as refund", () -> showDepositRefund(detail));
            }
            addTransactionExclusions(detail);
            addNav();
            return;
        }
        if (TransactionReviewState.canConfirmExisting(detail)) {
            String confirmLabel = detail.isSplit() ? "Confirm existing split"
                    : "Confirm current category";
            addButton(confirmLabel, () -> runMutation(
                    "Confirming transaction...",
                    () -> currentApi().markReviewed(detail.transaction.id, true),
                    () -> offerBillBudgetMatch(detail, detail.finalCategoryId)));
        }
        addSection("Categorize");
        Spinner categorySpinner = categorySpinner();
        root.addView(categorySpinner);
        addButton("Assign category", () -> {
            BudgetCategory category = selectedCategory(categorySpinner);
            if (category == null) {
                toast("No category selected.");
                return;
            }
            runMutation(
                    "Assigning category...",
                    () -> currentApi().assignCategory(detail.transaction.id, category.id, true),
                    () -> offerBillBudgetMatch(detail, category.id)
            );
        });
        if (detail.isSplit()) {
            addSection("Split state");
            for (TransactionAssignment assignment : detail.assignments) {
                addBody(describeCategory(assignment.categoryId) + " | " + MoneyFormatter.dollars(assignment.amountCents));
            }
            addButton("Edit split", () -> showSplitEditor(detail));
            addDangerButton("Remove split", () -> runMutation(
                    "Removing split...",
                    () -> currentApi().removeSplit(detail.transaction.id),
                    () -> afterTransactionSaved(detail.transaction.id)
            ));
        } else {
            addButton("Split transaction", () -> showSplitEditor(detail));
        }

        if (detail.finalCategoryId != null || detail.isSplit()) {
            addDangerButton("Remove category assignment", () -> runMutation(
                    "Removing category...",
                    () -> currentApi().removeCategory(detail.transaction.id),
                    () -> afterTransactionSaved(detail.transaction.id)
            ));
        }
        addTransactionExclusions(detail);
        addMerchantRuleControls(detail);
        addNav();
    }

    private void addTransactionExclusions(TransactionDetail detail) {
        addDangerButton("Ignore/exclude transaction", () -> runMutation(
                "Updating ignored state...",
                () -> currentApi().setIgnored(detail.transaction.id, true, "Excluded in Android"),
                () -> afterTransactionSaved(detail.transaction.id)));
        addSecondaryButton("Mark as transfer (exclude from budget)", () -> runMutation(
                "Marking transfer...",
                () -> currentApi().setIgnored(detail.transaction.id, true, "Transfer confirmed by household"),
                () -> afterTransactionSaved(detail.transaction.id)));
        addBody("Transfers stay in your bank history but do not count toward income or category spending.");
    }

    private void showTransactionMonthPicker(TransactionDetail detail) {
        showLoading("Loading budget months...");
        executeForSession(() -> {
            try {
                List<BudgetMonth> months = currentApi().getBudgetMonths();
                postIfActive(() -> {
                    beginScreen("Move Transaction");
                    addHeroCard(detail.transaction.displayName(), MoneyFormatter.dollars(detail.transaction.amountCents),
                            "Bank date: " + detail.transaction.occurredOn);
                    addBody("Choose the budget month this transaction belongs to. Its bank date and account balance stay the same.");
                    for (BudgetMonth month : months) {
                        if (month.id == detail.budgetMonthId) continue;
                        addButton(DashboardText.budgetMonth(month.month), () -> previewTransactionMove(detail, month));
                    }
                    addBody("Need a new month? Create it from the dashboard month arrows, then return here.");
                    addSecondaryButton("Cancel", () -> renderTransactionDetail(detail));
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not load budget months", exception));
            }
        });
    }

    private void previewTransactionMove(TransactionDetail detail, BudgetMonth month) {
        showLoading("Checking this move...");
        executeForSession(() -> {
            try {
                JSONObject preview = currentApi().moveTransactionMonth(detail.transaction.id, month.id, true, null);
                postIfActive(() -> {
                    beginScreen("Move Transaction");
                    addHeroCard(detail.transaction.displayName(), MoneyFormatter.dollars(detail.transaction.amountCents),
                            "Move to " + DashboardText.budgetMonth(month.month));
                    addBody(preview.optString("message"));
                    addBody("Bank date stays " + detail.transaction.occurredOn + ". Your account balance does not change.");
                    if (preview.optBoolean("can_move")) addButton("Move to " + DashboardText.budgetMonth(month.month),
                            () -> runMutation("Moving transaction...", () -> {
                                currentApi().moveTransactionMonth(detail.transaction.id, month.id, false, preview.optString("revision"));
                                saveConnectionPreferences(baseUrl, month.id);
                            }, () -> {
                                reviewingQueue = false;
                                refreshData(() -> showTransactionDetail(detail.transaction.id));
                            }));
                    addSecondaryButton("Choose another month", () -> showTransactionMonthPicker(detail));
                    addSecondaryButton("Cancel", () -> renderTransactionDetail(detail));
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not prepare move", exception));
            }
        });
    }

    private void showDepositIncomePicker(TransactionDetail detail) {
        showLoading("Loading income...");
        executeForSession(() -> {
            try {
                BudgetDetail budget = currentApi().getBudgetDetail(detail.budgetMonthId);
                postIfActive(() -> {
                    beginScreen("Apply to Income");
                    addHeroCard(detail.transaction.displayName(), MoneyFormatter.dollars(detail.transaction.amountCents),
                            DashboardText.budgetMonth(detail.budgetMonth));
                    addBody("Apply this deposit to received income. The planned amount and bank balance stay the same.");
                    if (detail.finalCategoryId != null) addBody("Applying income will remove this deposit's refund from its category.");
                    if (detail.incomeId != null) addBody("Changing income removes this deposit from " + detail.incomeName + " first.");
                    for (PlannedIncome income : budget.income) {
                        addSection(income.name);
                        boolean linked = detail.incomeId != null && detail.incomeId == income.id;
                        addBody("Received " + MoneyFormatter.dollars(income.receivedCents)
                                + (linked ? " (includes this deposit)" : " → " + MoneyFormatter.dollars((long) income.receivedCents + detail.transaction.amountCents)));
                        if (!linked || detail.needsReview) addButton((linked ? "Confirm " : "Apply to ") + income.name, () -> runMutation("Applying deposit...",
                                () -> currentApi().applyTransactionIncome(detail, income.id, null),
                                () -> afterTransactionSaved(detail.transaction.id, true)));
                    }
                    addSecondaryButton("Create new planned income", () -> showNewIncomeFromDeposit(detail));
                    addSecondaryButton("Cancel", () -> renderTransactionDetail(detail));
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not load income", exception));
            }
        });
    }

    private void showNewIncomeFromDeposit(TransactionDetail detail) {
        beginScreen("New Income from Deposit");
        addMetric("Deposit received", MoneyFormatter.dollars(detail.transaction.amountCents));
        addBody("Create income for " + DashboardText.budgetMonth(detail.budgetMonth) + " and apply this deposit once.");
        EditText name = new EditText(this);
        name.setHint("Income name");
        name.setSingleLine(true);
        name.setText(detail.transaction.displayName());
        root.addView(name);
        Spinner kind = new Spinner(this);
        ArrayAdapter<String> kinds = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item,
                new String[]{"Regular income", "Other income"});
        kinds.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        kind.setAdapter(kinds);
        root.addView(kind);
        EditText planned = moneyInput("Planned amount", detail.transaction.amountCents);
        addButton("Create income and apply deposit", () -> {
            String cleaned = name.getText().toString().trim();
            if (cleaned.isEmpty()) { toast("Enter an income name."); return; }
            try {
                int cents = MoneyFormatter.parseDollarAmountToCents(planned.getText().toString());
                if (cents < 0) { toast("Planned amount cannot be negative."); return; }
                JSONObject newIncome = new JSONObject().put("name", cleaned)
                        .put("kind", kind.getSelectedItemPosition() == 0 ? "main" : "sporadic").put("planned_cents", cents);
                runMutation("Creating income...", () -> currentApi().applyTransactionIncome(detail, null, newIncome),
                        () -> afterTransactionSaved(detail.transaction.id, true));
            } catch (Exception exception) { toast("Enter a valid planned amount."); }
        });
        addSecondaryButton("Cancel", () -> showDepositIncomePicker(detail));
    }

    private void showDepositRefund(TransactionDetail detail) {
        beginScreen("Apply Refund");
        addMetric("Refund", MoneyFormatter.dollars(detail.transaction.amountCents));
        addBody("Choose the category this deposit refunds. It reduces spending in that category.");
        if (detail.incomeId != null) addBody("This removes the deposit from received income in " + detail.incomeName + ".");
        Spinner category = categorySpinner();
        root.addView(category);
        addButton("Apply refund to category", () -> {
            BudgetCategory selected = selectedCategory(category);
            if (selected == null) { toast("Choose a category."); return; }
            runMutation("Applying refund...", () -> currentApi().assignRefund(detail.transaction.id, selected.id),
                    () -> afterTransactionSaved(detail.transaction.id, true));
        });
        if (detail.finalCategoryId != null) addSecondaryButton("Remove refund", () -> runMutation("Removing refund...",
                () -> currentApi().removeCategory(detail.transaction.id), () -> afterTransactionSaved(detail.transaction.id)));
        addSecondaryButton("Cancel", () -> renderTransactionDetail(detail));
    }

    private void showSplitEditor(TransactionDetail detail) {
        beginScreen("Split Transaction");
        long magnitude = Math.abs((long) detail.transaction.amountCents);
        if (magnitude > Integer.MAX_VALUE) {
            addWarning("This transaction exceeds the amount supported by the split editor.");
            addButton("Back to transaction", () -> showTransactionDetail(detail.transaction.id));
            addNav();
            return;
        }
        int totalCents = (int) magnitude;
        addMetric("Transaction", detail.transaction.displayName());
        addMetric("Amount to allocate", MoneyFormatter.dollars(totalCents));

        ArrayList<Spinner> categorySpinners = new ArrayList<>();
        ArrayList<EditText> amountInputs = new ArrayList<>();
        for (int i = 0; i < Math.max(3, detail.assignments.size()); i++) {
            addSection("Split line " + (i + 1));
            Spinner spinner = categorySpinner();
            categorySpinners.add(spinner);
            root.addView(spinner);
            int existingAmount = 0;
            if (i < detail.assignments.size()) {
                TransactionAssignment assignment = detail.assignments.get(i);
                setSpinnerToCategory(spinner, assignment.categoryId);
                existingAmount = assignment.amountCents;
            } else if (i == 0 && detail.assignments.isEmpty()) {
                existingAmount = totalCents;
            }
            amountInputs.add(moneyInput("Amount", existingAmount));
        }

        TextView remaining = new TextView(this);
        remaining.setTextSize(16);
        remaining.setPadding(0, 10, 0, 10);
        root.addView(remaining);
        Runnable updateRemaining = () -> updateSplitRemaining(amountInputs, remaining, totalCents);
        for (EditText input : amountInputs) {
            input.addTextChangedListener(new SimpleTextWatcher(updateRemaining));
        }
        updateRemaining.run();

        addButton("Save split", () -> {
            ArrayList<int[]> splits = new ArrayList<>();
            for (int i = 0; i < amountInputs.size(); i++) {
                String raw = amountInputs.get(i).getText().toString().trim();
                if (raw.isEmpty()) {
                    continue;
                }
                int cents;
                try {
                    cents = MoneyFormatter.parseDollarAmountToCents(raw);
                } catch (NumberFormatException exception) {
                    toast("Split amounts must be valid dollars.");
                    return;
                }
                if (cents <= 0) {
                    toast("Split amounts must be positive.");
                    return;
                }
                BudgetCategory category = selectedCategory(categorySpinners.get(i));
                if (category == null) {
                    toast("Choose a category for each split line.");
                    return;
                }
                splits.add(new int[]{category.id, cents});
            }
            if (splits.size() < 2) {
                toast(BudgetScreenState.splitValidationMessage(totalCents, splitAmounts(splits)));
                return;
            }
            String validation = BudgetScreenState.splitValidationMessage(totalCents, splitAmounts(splits));
            if (!validation.isEmpty()) {
                toast(validation);
                return;
            }
            runMutation(
                    "Saving split...",
                    () -> currentApi().splitTransaction(detail.transaction.id, splits, true),
                    () -> afterTransactionSaved(detail.transaction.id, true)
            );
        });
        addButton("Back to transaction", () -> showTransactionDetail(detail.transaction.id));
        addNav();
    }

    private void updateSplitRemaining(List<EditText> amountInputs, TextView remaining, int totalCents) {
        long allocated = 0;
        for (EditText input : amountInputs) {
            String raw = input.getText().toString().trim();
            if (raw.isEmpty()) {
                continue;
            }
            try {
                allocated += MoneyFormatter.parseDollarAmountToCents(raw);
            } catch (NumberFormatException ignored) {
                // Save validation gives the precise error; the preview just avoids crashing while typing.
            }
        }
        long left = totalCents - allocated;
        remaining.setText("Remaining to allocate: " + MoneyFormatter.dollars(left));
        remaining.setTextColor(left == 0 ? 0xFF155724 : 0xFF856404);
    }

    private void afterTransactionSaved(int transactionId) {
        afterTransactionSaved(transactionId, false);
    }

    private void offerBillBudgetMatch(TransactionDetail detail, Integer categoryId) {
        int transactionId = detail.transaction.id;
        Runnable finish = () -> afterTransactionSaved(transactionId, true);
        if (detail.transaction.pending || categoryId == null || budgetDetail == null
                || budgetDetail.expectedBills.stream().noneMatch(bill -> categoryId.equals(bill.budgetCategoryId))) {
            finish.run();
            return;
        }
        executeForSession(() -> {
            try {
                JSONObject offer = currentApi().matchBillBudget(transactionId, null);
                postIfActive(() -> {
                    if (offer == null) {
                        finish.run();
                        return;
                    }
                    String expense = MoneyFormatter.dollars(offer.optInt("expense_cents"));
                    new AlertDialog.Builder(this)
                            .setTitle("Match bill budget to this expense?")
                            .setMessage("Posted expense: " + expense
                                    + "\n\n" + offer.optString("bill_name") + " bill: "
                                    + MoneyFormatter.dollars(offer.optInt("bill_amount_cents")) + " → " + expense
                                    + "\n" + offer.optString("category_name") + " budget: "
                                    + MoneyFormatter.dollars(offer.optInt("planned_cents")) + " → " + expense)
                            .setNegativeButton("Keep current amounts", (dialog, which) -> finish.run())
                            .setPositiveButton("Match expense", (dialog, which) -> runMutation(
                                    "Adjusting bill budget...", () -> currentApi().matchBillBudget(transactionId, offer), finish))
                            .setOnCancelListener(dialog -> finish.run())
                            .show();
                });
            } catch (Exception exception) {
                postIfActive(() -> {
                    if (handleExpiredSession(exception)) return;
                    toast("Expense saved. Could not check its linked bill amount.");
                    finish.run();
                });
            }
        });
    }

    private void afterTransactionSaved(int transactionId, boolean rewardReview) {
        boolean hadPending = reviewQueue.stream().anyMatch(pending -> pending.transaction.id == transactionId);
        refreshData(() -> {
            boolean confirmedReviewed = transactions.stream().anyMatch(detail ->
                    detail.transaction.id == transactionId && !detail.needsReview && !detail.transaction.ignored);
            CelebrationPolicy.Reward reward = CelebrationPolicy.reviewReward(
                    rewardReview && confirmedReviewed, hadPending, reviewQueue.isEmpty(), true);
            Runnable afterRender = () -> showReviewReward(reward, "Saved and reviewed. One more handled!");
            if (!reviewingQueue) {
                showTransactionDetail(transactionId, afterRender);
                return;
            }
            for (TransactionDetail pending : reviewQueue) {
                if (pending.transaction.id == transactionId) {
                    showTransactionDetail(transactionId, afterRender);
                    return;
                }
            }
            for (TransactionDetail next : reviewQueue) {
                if (next.transaction.id != transactionId) {
                    showTransactionDetail(next.transaction.id, afterRender);
                    return;
                }
            }
            showTransactions(true);
            afterRender.run();
        });
    }

    private void addBudgetImpact(TransactionDetail detail) {
        if (detail.incomeId != null) {
            addMetric("Budget impact", MoneyFormatter.dollars(detail.transaction.amountCents) + " received in " + detail.incomeName);
            return;
        }
        if (detail.transaction.ignored) {
            addMetric("Budget impact", "Ignored; not counted in spending");
            return;
        }
        if (detail.isSplit()) {
            addSection("Budget impact");
            for (TransactionAssignment assignment : detail.assignments) {
                BudgetCategory category = BudgetScreenState.findCategory(
                        assignment.categoryId,
                        summary == null ? null : summary.categories
                );
                if (category != null) {
                    addBody(category.name + " remaining now: " + MoneyFormatter.dollars(category.remainingCents));
                    if (category.isOverspent()) {
                        addWarning(category.name + " is overspent.");
                    }
                }
            }
            return;
        }
        Integer impactCategoryId = detail.finalCategoryId != null ? detail.finalCategoryId : detail.suggestedCategoryId;
        BudgetCategory category = impactCategoryId == null
                ? null
                : BudgetScreenState.findCategory(impactCategoryId, summary == null ? null : summary.categories);
        if (category == null) {
            addMetric("Budget impact", "No category impact yet");
            return;
        }
        if (detail.finalCategoryId != null) {
            addMetric("Budget impact", category.name + " remaining now: " + MoneyFormatter.dollars(category.remainingCents));
            if (category.isOverspent()) {
                addWarning(category.name + " is overspent.");
            }
        } else {
            addMetric("Suggested category remaining", category.name + ": " + MoneyFormatter.dollars(category.remainingCents));
            addBody("This suggestion has not been assigned. Save a category to update the budget.");
        }
    }

    private void addMerchantRuleControls(TransactionDetail detail) {
        addSection("Merchant rule");
        addSecondaryButton("Manage merchant rules", this::showMerchantRules);
        MerchantRule matchingRule = findMatchingRule(detail);
        if (matchingRule != null) {
            addBody("Existing rule: " + matchingRule.merchantMatchText + " -> " + matchingRule.categoryName);
            addDangerButton("Archive matching rule", () -> runMutation(
                    "Archiving merchant rule...",
                    () -> currentApi().archiveMerchantRule(matchingRule.id),
                    () -> refreshData(() -> showTransactionDetail(detail.transaction.id))
            ));
            return;
        }
        addBody("A new rule affects future matching transactions. Current unreviewed matches are optional.");
        Spinner ruleCategory = categorySpinner();
        root.addView(ruleCategory);
        CheckBox applyExisting = new CheckBox(this);
        applyExisting.setText("Also apply to current unreviewed matches");
        applyExisting.setChecked(false);
        root.addView(applyExisting);
        addButton("Create merchant rule", () -> {
            BudgetCategory category = selectedCategory(ruleCategory);
            if (category == null) {
                toast("No category selected.");
                return;
            }
            boolean includeExisting = applyExisting.isChecked();
            runMutation(
                    "Creating merchant rule...",
                    () -> currentApi().createMerchantRuleFromTransaction(detail.transaction.id, category.id, includeExisting),
                    () -> refreshData(() -> showTransactionDetail(detail.transaction.id))
            );
        });
    }

    private String describeSuggestion(TransactionDetail detail) {
        if (detail.suggestionSource == null || detail.suggestionSource.isEmpty()) {
            return "None";
        }
        String category = detail.suggestedCategoryId == null ? "" : " -> " + describeCategory(detail.suggestedCategoryId);
        String reason = detail.suggestionReason == null || detail.suggestionReason.isEmpty()
                ? ""
                : " (" + detail.suggestionReason + ")";
        return detail.suggestionSource + category + reason;
    }

    private void showMerchantRules() {
        showLoading("Loading merchant rules...");
        executeForSession(() -> {
            try {
                List<MerchantRule> loaded = currentApi().getMerchantRules();
                postIfActive(() -> {
                    merchantRules = loaded;
                    renderMerchantRules(false);
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not load merchant rules", exception));
            }
        });
    }

    private void renderMerchantRules(boolean includeDeleted) {
        beginScreen("Merchant rules");
        addBody("Rules assign categories to future matching transactions. You still review those transactions.");
        List<MerchantRule> sorted = new ArrayList<>(merchantRules);
        sorted.sort((left, right) -> {
            if (left.active != right.active) return left.active ? -1 : 1;
            return String.CASE_INSENSITIVE_ORDER.compare(left.merchantMatchText, right.merchantMatchText);
        });
        long activeCount = sorted.stream().filter(rule -> rule.active).count();
        addSection(activeCount + " active rule" + (activeCount == 1 ? "" : "s"));
        if (activeCount == 0) addBody("Create a rule from a transaction's detail screen.");
        if (activeCount < sorted.size()) {
            CheckBox deleted = new CheckBox(this);
            deleted.setText("Show deleted rules");
            deleted.setChecked(includeDeleted);
            deleted.setOnCheckedChangeListener((button, checked) -> renderMerchantRules(checked));
            root.addView(deleted);
        }
        for (MerchantRule rule : sorted) {
            if (!rule.active && !includeDeleted) continue;
            LinearLayout card = cardLayout(COLOR_SURFACE, COLOR_BORDER);
            TextView merchant = smallLabel(rule.merchantMatchText);
            merchant.setTextSize(17);
            card.addView(merchant);
            card.addView(mutedText(rule.categoryName + (rule.active ? "" : " · Deleted")));
            if (rule.active) {
                LinearLayout actions = new LinearLayout(this);
                for (String label : new String[]{"Edit", "Delete"}) {
                    Button button = new Button(this);
                    button.setText(label);
                    button.setAllCaps(false);
                    button.setContentDescription(label + " rule for " + rule.merchantMatchText);
                    button.setTextColor("Delete".equals(label) ? COLOR_DANGER_TEXT : COLOR_PRIMARY_DARK);
                    button.setOnClickListener(view -> {
                        if ("Edit".equals(label)) showMerchantRuleEditor(rule);
                        else confirmDeleteMerchantRule(rule);
                    });
                    actions.addView(button, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
                }
                card.addView(actions);
            }
            root.addView(card);
        }
        addSecondaryButton("Back to transactions", () -> showTransactions(reviewingQueue));
        addNav();
    }

    private void showMerchantRuleEditor(MerchantRule rule) {
        beginScreen("Edit merchant rule");
        addBody("Changes apply to future matches. Existing transaction categories stay as they are.");
        addSection("Merchant text to match");
        EditText match = new EditText(this);
        match.setSingleLine(true);
        match.setText(rule.merchantMatchText);
        root.addView(match);
        addSection("Category");
        addBody("Current category: " + rule.categoryName);
        Spinner category = categorySpinner();
        setSpinnerToCategory(category, rule.categoryId);
        root.addView(category);
        addButton("Save rule", () -> {
            String text = match.getText().toString().trim();
            BudgetCategory selected = selectedCategory(category);
            if (text.isEmpty()) {
                toast("Enter merchant text to match.");
                return;
            }
            if (selected == null) {
                toast("Choose an active category.");
                return;
            }
            runMutation("Saving merchant rule...",
                    () -> currentApi().updateMerchantRule(rule.id, text, selected.id), this::showMerchantRules);
        });
        addSecondaryButton("Cancel", this::showMerchantRules);
    }

    private void confirmDeleteMerchantRule(MerchantRule rule) {
        new AlertDialog.Builder(this)
                .setTitle("Delete merchant rule?")
                .setMessage("Stop automatically categorizing matches for \"" + rule.merchantMatchText
                        + "\"? Past transactions and their categories will stay unchanged.")
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Delete", (dialog, which) -> runMutation("Deleting merchant rule...",
                        () -> currentApi().archiveMerchantRule(rule.id), this::showMerchantRules))
                .show();
    }

    private MerchantRule findMatchingRule(TransactionDetail detail) {
        if (detail.matchingRuleId != null) {
            for (MerchantRule rule : merchantRules) {
                if (rule.active && rule.id == detail.matchingRuleId) {
                    return rule;
                }
            }
        }
        return null;
    }

    private void showSettings() {
        if (authToken == null || authToken.isEmpty()) {
            showLogin("Log in to view settings.");
            return;
        }
        showLoading("Loading settings...");
        executeForSession(() -> {
            try {
                JSONObject accountSettings = currentApi().getAccountSettings();
                AppDiagnostics diagnostics = currentApi().getDiagnostics();
                JSONObject loadedBankStatus = budgetMonthId > 0 ? currentApi().getBankStatus(requestMonthId()) : new JSONObject();
                List<CashAccount> loadedBankAccounts = new ArrayList<>();
                JSONArray accountArray = loadedBankStatus.optJSONArray("accounts");
                if (accountArray != null) {
                    for (int i = 0; i < accountArray.length(); i++) {
                        loadedBankAccounts.add(CashAccount.fromJson(accountArray.getJSONObject(i)));
                    }
                }
                postIfActive(() -> {
                    bankStatus = loadedBankStatus;
                    accounts = loadedBankAccounts;
                    renderSettings(accountSettings, diagnostics, null);
                });
            } catch (Exception exception) {
                postIfActive(() -> {
                    if (!handleExpiredSession(exception)) {
                        renderSettings(null, null, userFacingError(exception));
                    }
                });
            }
        });
    }

    private void addDemoSetting() {
        addSection("Demo mode");
        Switch toggle = new Switch(this);
        toggle.setText("Use dummy account data");
        toggle.setChecked(demoMode);
        toggle.setOnCheckedChangeListener((button, enabled) -> {
            if (enabled) startDemoMode();
            else leaveDemoMode();
        });
        root.addView(toggle);
        addBody("Demo changes are cleared when you leave demo mode. Your real household stays separate.");
    }

    private void addDailyReminderSetting() {
        DailyReminder.Scope scope = dailyReminder.activeScope();
        if (scope == null) return;
        addSection("Daily reminder");
        Switch toggle = new Switch(this);
        toggle.setText("Remind me to check Ledger");
        toggle.setChecked(scope.enabled());
        root.addView(toggle);
        addBody("Get a reminder around your chosen time if you haven't opened Ledger on this phone today.");

        boolean is24Hour = android.text.format.DateFormat.is24HourFormat(this);
        DateTimeFormatter timeFormat = DateTimeFormatter.ofPattern(is24Hour ? "HH:mm" : "h:mm a");
        Button timeButton = addSecondaryButton("", () -> {
            LocalTime time = scope.time();
            new TimePickerDialog(this, (picker, hour, minute) -> {
                if (!dailyReminder.isCurrent(scope)) return;
                dailyReminder.setTime(scope, LocalTime.of(hour, minute));
                if (refreshReminderSetting != null) refreshReminderSetting.run();
            }, time.getHour(), time.getMinute(), is24Hour).show();
        });
        TextView blocked = addBody("Android notifications are off for this reminder.");
        Button systemSettings = addSecondaryButton("Open Android notification settings", () -> {
            startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, getPackageName()));
        });
        refreshReminderSetting = () -> {
            boolean enabled = scope.enabled();
            timeButton.setText("Reminder time: " + scope.time().format(timeFormat));
            timeButton.setVisibility(enabled ? View.VISIBLE : View.GONE);
            int blockedVisibility = enabled && !dailyReminder.notificationsAllowed() ? View.VISIBLE : View.GONE;
            blocked.setVisibility(blockedVisibility);
            systemSettings.setVisibility(blockedVisibility);
        };
        toggle.setOnCheckedChangeListener((button, enabled) -> {
            if (!dailyReminder.isCurrent(scope)) return;
            if (enabled) dailyReminder.createChannel();
            dailyReminder.setEnabled(scope, enabled);
            refreshReminderSetting.run();
            if (enabled && Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQUEST_REMINDER_PERMISSION);
            }
        });
        refreshReminderSetting.run();
    }

    private void startDemoMode() {
        if (!demoMode && !preferences().getStringSet(uncertainWritesKey(), new HashSet<>()).isEmpty()) {
            showSettings();
            toast("Check the previous account update before starting a demo.");
            return;
        }
        if (!demoMode && hasPendingFundAction()) {
            showLoading("Loading the fund request that needs confirmation...");
            refreshData(() -> {
                showFunds();
                toast("Confirm your pending fund request before starting a demo.");
            });
            return;
        }
        if (demoMode) demoStore.leave();
        advanceSession();
        clearFinancialData();
        loadPreferences();
        if (authToken == null || authToken.isEmpty()) {
            showLogin("Log in to your real account before starting a private demo.");
            return;
        }
        String origin = baseUrl;
        showLoading("Preparing a fresh fictional household...");
        executeForSession(() -> {
            try {
                JSONObject started = currentApi().startDemo();
                postIfActive(() -> {
                    if (!demoStore.enter(started, origin)) {
                        cleanupExecutor.execute(() -> {
                            try { FamilyFinanceApi.demo(origin, started.optString("token")).exitDemo(); }
                            catch (Exception ignored) { /* Server expiry still bounds the discarded session. */ }
                        });
                        showError("Could not save demo session", new IllegalStateException("Please try starting demo mode again."));
                        return;
                    }
                    advanceSession();
                    clearFinancialData();
                    loadPreferences();
                    showLoading("Loading demo data...");
                    refreshData(this::showDashboard);
                    retryDemoCleanup();
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not start demo mode", exception));
            }
        });
    }

    private void leaveDemoMode() {
        if (!demoMode) return;
        // Exit is local immediately, even offline or while a demo request is finishing.
        // The old task keeps its own API and preferences; its UI callbacks are fenced.
        advanceSession();
        demoStore.leave();
        clearFinancialData();
        loadPreferences();
        retryDemoCleanup();
        if (authToken == null || authToken.isEmpty()) {
            showLogin("Demo ended and its changes were discarded. Log in to your real account.");
        } else {
            showLoading("Demo ended. Loading your real household...");
            refreshData(this::showDashboard);
        }
    }

    private void handleDemoExpired() {
        advanceSession();
        demoStore.preferences().edit().putLong("session_expires_at", 0).apply();
        dailyReminder.sessionChanged(false);
        clearFinancialData();
        beginScreen("Demo session ended");
        addBody("This temporary demo expired or the server restarted. Start a fresh demo to continue with new sample data.");
        addButton("Start a fresh demo", this::startDemoMode);
        addSecondaryButton("Return to my real account", this::leaveDemoMode);
    }

    private void retryDemoCleanup() {
        List<DemoModeStore.Cleanup> abandoned = demoStore.pendingCleanup();
        if (abandoned.isEmpty()) return;
        cleanupExecutor.execute(() -> {
            for (DemoModeStore.Cleanup item : abandoned) {
                boolean finished = item.token.isEmpty() || item.origin.isEmpty();
                if (!finished) {
                    try { FamilyFinanceApi.demo(item.origin, item.token).exitDemo(); finished = true; }
                    catch (ApiException exception) { finished = exception.status == 401 || exception.status == 404; }
                }
                if (finished) mainHandler.post(() -> demoStore.cleanupFinished(item.scope));
            }
        });
    }

    private void renderSettings(JSONObject accountSettings, AppDiagnostics diagnostics, String errorMessage) {
        beginScreen("Accounts / Settings");
        addDemoSetting();
        addDailyReminderSetting();
        addSecondaryButton("Payday schedules", this::showPaydaySchedules);
        String uncertainKey = uncertainWritesKey();
        if (!demoMode && !preferences().getStringSet(uncertainKey, new HashSet<>()).isEmpty()) {
            addWarning("An account update lost its response. Check the affected budget, transactions or settings before entering demo mode; the change may already have been saved.");
            if (accountSettings != null) addSecondaryButton("I've checked the saved account changes", () -> {
                preferences().edit().remove(uncertainKey).commit();
                renderSettings(accountSettings, diagnostics, errorMessage);
            });
        }
        addCelebrationSetting();
        if (errorMessage != null && !errorMessage.trim().isEmpty()) {
            addWarning("Could not load diagnostics: " + errorMessage);
        }
        if (!demoMode) {
        addSection("Backend connection");
        EditText baseUrlInput = new EditText(this);
        baseUrlInput.setHint("Backend URL");
        baseUrlInput.setSingleLine(true);
        baseUrlInput.setText(baseUrl);
        root.addView(baseUrlInput);
        addFact("Signed in", blankAsDash(currentUserName) + "  |  " + blankAsDash(householdName));
        addFact("Current user ID", currentUserId == 0 ? "-" : Integer.toString(currentUserId));
        addFact("Household ID", householdId == 0 ? "-" : Integer.toString(householdId));
        addFact("Bank mode", bankStatus.optString("mode", "unavailable"));
        if (diagnostics != null) {
            addSection("Diagnostics");
            addFact("Backend reachable", diagnostics.backendReachable ? "Yes" : "No");
            addFact("Database initialized", diagnostics.databaseInitialized ? "Yes" : "No");
            addFact("Plaid sandbox only", diagnostics.plaidSandboxOnly ? "Yes" : "No");
            for (BudgetMonth month : budgetMonths) {
                if (month.id == diagnostics.activeBudgetMonthId) addFact("Active budget month", DashboardText.budgetMonth(month.month));
            }
            addFact("Integrity", diagnostics.integrityOk ? "OK" : "Needs attention");
            addFact("Diagnostic user", blankAsDash(diagnostics.userName));
            addFact("Diagnostic household", blankAsDash(diagnostics.householdName));
            if (!diagnostics.checks.isEmpty()) {
                addSection("Integrity checks");
                for (AppDiagnostics.DiagnosticCheck check : diagnostics.checks) {
                    String line = (check.ok ? "OK: " : "Needs attention: ") + check.message;
                    if (check.count > 0) {
                        line = line + " (" + check.count + ")";
                    }
                    if (check.ok) {
                        addBody(line);
                    } else {
                        addWarning(line);
                    }
                }
            }
        }
        addButton("Save and reload", () -> {
            try {
                saveConnectionPreferences(baseUrlInput.getText().toString(), budgetMonthId);
            } catch (IllegalArgumentException exception) {
                toast(exception.getMessage());
                return;
            }
            if (authToken.isEmpty()) {
                showLogin("Backend changed. Log in to load this household.");
                return;
            }
            showLoading("Reloading...");
            refreshData(this::showDashboard);
        });
        }
        addButton("Refresh diagnostics", this::showSettings);

        addSection("Account");
        JSONObject user = accountSettings == null ? null : accountSettings.optJSONObject("user");
        JSONObject household = accountSettings == null ? null : accountSettings.optJSONObject("household");
        addFact("User", user == null ? blankAsDash(currentUserName) : blankAsDash(user.optString("name")));
        addFact("Username", user == null ? "-" : blankAsDash(user.optString("username")));
        addFact("Household", household == null ? blankAsDash(householdName) : blankAsDash(household.optString("name")));
        EditText displayNameInput = new EditText(this);
        displayNameInput.setHint("Display name");
        displayNameInput.setSingleLine(true);
        displayNameInput.setText(user == null ? currentUserName : user.optString("name"));
        root.addView(displayNameInput);
        addButton("Update display name", () -> {
            String displayName = displayNameInput.getText().toString().trim();
            if (displayName.isEmpty()) {
                toast("Enter a display name.");
                return;
            }
            runMutation(
                    "Updating display name...",
                    () -> currentApi().updateDisplayName(displayName),
                    () -> {
                        currentUserName = displayName;
                        preferences().edit().putString("current_user_name", displayName).apply();
                        showSettings();
                    }
            );
        });
        if (!demoMode) {
        EditText currentPasswordInput = new EditText(this);
        currentPasswordInput.setHint("Current password");
        currentPasswordInput.setSingleLine(true);
        currentPasswordInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        root.addView(currentPasswordInput);
        EditText newPasswordInput = new EditText(this);
        newPasswordInput.setHint("New password");
        newPasswordInput.setSingleLine(true);
        newPasswordInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        root.addView(newPasswordInput);
        addDangerButton("Change password", () -> {
            String currentPassword = currentPasswordInput.getText().toString();
            String newPassword = newPasswordInput.getText().toString();
            if (currentPassword.isEmpty() || newPassword.isEmpty()) {
                toast("Enter current and new passwords.");
                return;
            }
            if (newPassword.length() < (BuildConfig.DEBUG ? 8 : 12)) {
                toast("New password must be at least " + (BuildConfig.DEBUG ? 8 : 12) + " characters.");
                return;
            }
            runMutation(
                    "Changing password...",
                    () -> currentApi().changePassword(currentPassword, newPassword),
                    () -> {
                        clearSession();
                        showLogin("Password changed. Log in again with your new password.");
                    }
            );
        });
        if (user != null) {
            addSecondaryButton("Change username or email", () -> showChangeIdentifiers(user));
            if ("owner".equals(user.optString("role"))) addButton("Manage household access", this::showHouseholdManagement);
        }
        addDangerButton("Sign out all devices", () -> confirmAction("Sign out all devices?",
                "This also signs out this phone and cancels outstanding codes that you issued.", () ->
                        runMutation("Signing out devices...", () -> currentApi().revokeSessions(), this::showRevokedSession)));
        addDangerButton("Log out", this::logout);
        } else {
            addBody("Invitations, household membership, export, and login recovery are for your real household. Leave demo mode to manage them.");
        }

        addSection(demoMode ? "Demo bank connection" : "Bank connection");
        if ((demoMode || BuildConfig.BANK_LINKING_ENABLED) && bankStatus.optBoolean("enabled")) {
            String bankName = bankStatus.isNull("institution_name") ? "Bank" : bankStatus.optString("institution_name", "Bank");
            String state = bankStatus.optString("connection_state");
            int connectionId = bankStatus.optInt("connection_id");
            if (connectionId > 0) addFact("Institution", bankName);
            if ("recovery_hold".equals(state)) addWarning("Private support must verify current bank consent before imports can resume.");
            if (!bankStatus.isNull("import_from_date")) {
                addBody("This connection imports transactions from " + bankStatus.optString("import_from_date")
                        + ". Review the dates around the change and add any missing activity manually.");
            }
            JSONObject pending = savedBankAttempt();
            if (pending != null && pending.has("link_session_id")) {
                addSecondaryButton("Check previous bank authorization", () -> finishBankLink(pending));
                addSecondaryButton("Cancel previous bank authorization", () -> cancelPendingBankLink(pending));
            } else if (pending != null) {
                addSecondaryButton("Cancel previous bank authorization", () -> cancelPendingBankLink(pending));
            }
            if (!bankStatus.isNull("pending_link_purpose") && (pending == null || !pending.has("link_session_id"))) {
                addButton("Resume bank authorization", () -> preparePlaidLink(bankStatus.optString("pending_link_purpose")));
            } else if (bankStatus.optBoolean("can_connect")) {
                addButton("Connect bank", () -> confirmAction("Connect one bank",
                        "One bank login can share eligible checking and savings accounts. All household members can see the selected accounts and transactions.",
                        () -> preparePlaidLink("connect")));
            } else if (bankStatus.optBoolean("can_manage") && bankStatus.optBoolean("connected")) {
                addButton("Reconnect", () -> preparePlaidLink("repair"));
            } else if ("needs_support".equals(state)) {
                addWarning("The last bank authorization needs private support before a new connection can start.");
            } else if ("pending".equals(state)) {
                addBody("A household owner has a bank authorization in progress.");
            } else if (!bankStatus.optBoolean("connected") && connectionId == 0) {
                addBody("New bank connections are unavailable for this household. You can still plan your budget and add paydays.");
            }
            if (connectionId > 0 && bankStatus.optBoolean("can_manage")) {
                addDangerButton("disconnecting".equals(state) ? "Retry disconnect" : "Disconnect",
                        () -> confirmAction("Disconnect bank?",
                                "Ledger will stop importing and exclude these balances. Transactions and budget history stay. Release funded reserves backed by this bank first.",
                                () -> runMutation("Disconnecting bank...", () -> currentApi().disconnectBank(connectionId),
                                        () -> refreshData(this::showSettings))));
            }
            if (bankStatus.optBoolean("connected")) {
                addButton("Request fresh bank data", this::requestFreshBankData);
                addBody(demoMode ? "Request an update from the simulated bank and import available fictional transactions." : "Ask your bank through Plaid for a newer bank update, then import what becomes available. It may take a minute or longer.");
                JSONObject refresh = bankStatus.optJSONObject("refresh");
                if (refresh != null) {
                    if (!refresh.isNull("requested_at")) addFact("Fresh data requested (UTC)", refresh.optString("requested_at"));
                    if (!refresh.optString("message").isEmpty()) addBody(refresh.optString("message"));
                    int retrySeconds = refresh.optInt("retry_after_seconds");
                    if (retrySeconds > 0) addBody("Another fresh request can be made in about " + retrySeconds
                            + (demoMode ? " seconds. Available data syncs automatically when you reopen the app." : " seconds. Available data syncs automatically when you reopen the app."));
                }
            }
            addFact("Balances checked (UTC)", bankStatus.optString("balance_checked_at", "Not checked"));
            addFact("Transactions downloaded (UTC)", bankStatus.optString("transactions_checked_at", "Not downloaded"));
            addFact("Bank transaction update", bankStatus.optString("transactions_updated_at", "Unavailable"));
            addFact("History complete", bankStatus.optBoolean("history_complete") ? "Yes" : "Waiting for bank history");
            addBody(demoMode ? "Reconnect repairs the simulated connection. Opening or returning to the app automatically imports available fictional bank activity when due." : "Reconnect renews or repairs bank authorization. Opening or returning to the app checks balances and imports available transactions if the last sync was three hours ago or on a previous day. Refresh household data reads saved app data.");
            JSONArray issues = bankStatus.optJSONArray("issues");
            if (issues != null) for (int i=0; i<issues.length(); i++) addWarning(issues.optString(i));
            addBody(demoMode ? "Review the fictional balances and transactions, transfers, refunds and bills before confirming this demo month." : "Before confirming, compare each included account's available and current balances and recent posted/pending transactions with your bank. Review transfers, refunds, duplicate manual entries, and bills already paid. Bank data does not automatically mark bills paid or record income in your plan.");
            if (bankStatus.optBoolean("can_reconcile")) {
                addButton(demoMode ? "I reviewed and confirmed this demo month" : "I compared my bank and confirmed this month's data", () -> runMutation(
                        "Saving bank reconciliation...",
                        () -> currentApi().reconcileBank(budgetMonthId, bankStatus.optString("revision")),
                        () -> refreshData(this::showSettings)));
            }
            addFact("Reconciled this month", bankStatus.optBoolean("reconciled") ? "Yes" : "No");
        } else {
            addBody("Bank linking is not enabled on this backend.");
        }

        addSection("Account inclusion");
        if (accounts.isEmpty()) {
            addBody("No checking or savings accounts connected yet.");
        } else {
            for (CashAccount account : accounts) {
                boolean historical = account.plaidItemId > 0 && bankStatus.has("connection_state")
                        && (account.plaidItemId != bankStatus.optInt("connection_id") || !bankStatus.optBoolean("connected"));
                if (historical) {
                    addBody(account.name + " · " + account.accountType + " · past connection");
                    continue;
                }
                addBody(account.name
                        + " | " + account.accountType
                        + " | " + MoneyFormatter.dollars(account.balanceCents)
                        + " | mask " + blankAsDash(account.mask)
                        + " | " + (account.includedInCashReality ? "included" : "excluded"));
                addFact("Available", account.availableBalanceCents == null ? "Unavailable" : MoneyFormatter.dollars(account.availableBalanceCents));
                addFact("Current", account.currentBalanceCents == null ? "Unavailable" : MoneyFormatter.dollars(account.currentBalanceCents));
                addButton(
                        account.includedInCashReality ? "Exclude " + account.name : "Include " + account.name,
                        () -> runMutation(
                                "Updating account inclusion...",
                                () -> currentApi().setAccountIncluded(account.id, !account.includedInCashReality),
                                () -> refreshData(this::showSettings)
                        )
                );
            }
        }
        addNav();
    }

    private void confirmAction(String title, String message, Runnable action) {
        long generation = sessionGeneration.current();
        new AlertDialog.Builder(this).setTitle(title).setMessage(message)
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Continue", (dialog, which) -> {
                    if (sessionGeneration.accepts(generation)) action.run();
                }).show();
    }

    private void showRevokedSession() {
        clearSession();
        showLogin("This session ended. Log in to continue.");
    }

    private void showChangeIdentifiers(JSONObject user) {
        beginScreen("Change sign-in details");
        EditText username = privateInput("Username", false);
        username.setText(user.optString("username"));
        EditText email = privateInput("Email (optional)", false);
        email.setText(user.isNull("email") ? "" : user.optString("email"));
        EditText password = privateInput("Current password", true);
        addButton("Save sign-in details", () -> {
            String newUsername = username.getText().toString().trim();
            String newEmail = email.getText().toString().trim();
            String currentPassword = password.getText().toString();
            runMutation("Saving sign-in details...",
                    () -> currentApi().updateIdentifiers(newUsername, newEmail, currentPassword), this::showSettings);
        });
        addSecondaryButton("Back to settings", this::showSettings);
    }

    private void showHouseholdManagement() {
        showLoading("Loading household access...");
        executeForSession(() -> {
            try {
                JSONObject management = currentApi().getHouseholdManagement();
                postIfActive(() -> renderHouseholdManagement(management));
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not load household access", exception));
            }
        });
    }

    private void renderHouseholdManagement(JSONObject management) {
        beginScreen("Household access");
        addFact("Household", householdName);
        addFact("Private support reference", Integer.toString(householdId));
        JSONArray members = management.optJSONArray("members");
        if (members != null) for (int i = 0; i < members.length(); i++) {
            JSONObject member = members.optJSONObject(i);
            if (member == null) continue;
            int id = member.optInt("id");
            String name = member.optString("name");
            addFact(name, "owner".equals(member.optString("role")) ? "Owner" : "Member");
            if (id != currentUserId) {
                addSecondaryButton("Transfer ownership to " + name, () -> confirmAction("Transfer ownership?",
                        name + " will become an owner. You will stay in this household as a member and sign in again.",
                        () -> runMutation("Transferring ownership...", () -> currentApi().changeHouseholdMembership(id, true),
                                this::showRevokedSession)));
                addDangerButton("Remove " + name, () -> confirmAction("Remove household access?",
                        name + " will be signed out and lose access to these finances.",
                        () -> runMutation("Removing access...", () -> currentApi().changeHouseholdMembership(id, false),
                                this::showHouseholdManagement)));
            }
        }
        if (management.optBoolean("enrollment_enabled")) {
            addButton("Invite someone to share this household", () -> confirmAction("Share household finances?",
                    "An invitee who accepts can see this household’s budgets, balances and transactions.",
                    this::issueHouseholdInvitation));
        } else {
            addBody("New invitations are paused.");
        }
        JSONArray invitations = management.optJSONArray("invitations");
        if (invitations != null) for (int i = 0; i < invitations.length(); i++) {
            JSONObject invitation = invitations.optJSONObject(i);
            if (invitation == null) continue;
            String id = invitation.optString("id");
            long expiry = invitation.optLong("expires_at");
            addFact("Invitation " + id.substring(0, Math.min(id.length(), 8)),
                    "Expires " + java.time.Instant.ofEpochSecond(expiry).atZone(ZoneId.systemDefault())
                            .format(DateTimeFormatter.ofPattern("MMM d, h:mm a")));
            addSecondaryButton("Cancel this invitation", () -> confirmAction("Cancel invitation?",
                    "The invitation code will stop working.", () -> runMutation("Cancelling invitation...",
                            () -> currentApi().revokeHouseholdInvitation(id), this::showHouseholdManagement)));
        }
        addSecondaryButton("Export household records", () -> {
            exportRequestCode = nextPrivateRequestCode();
            exportGeneration = sessionGeneration.current();
            startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("application/json").putExtra(Intent.EXTRA_TITLE, "Ledger-household.json"), exportRequestCode);
        });
        addDangerButton("Close household", this::showCloseHousehold);
        addSecondaryButton("Back to settings", this::showSettings);
    }

    private void issueHouseholdInvitation() {
        showLoading("Creating invitation...");
        executeForSession(() -> {
            try {
                JSONObject invitation = currentApi().issueHouseholdInvitation();
                postIfActive(() -> {
                    beginScreen("Share your household");
                    addBody("Give this single-use code privately to the person you invited. It expires in 48 hours.");
                    TextView code = addBody(invitation.optString("code"));
                    code.setTextIsSelectable(true);
                    addSecondaryButton("Done", this::showHouseholdManagement);
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not issue the invitation", exception));
            }
        });
    }

    private void saveHouseholdExport(android.net.Uri destination) {
        if (demoMode || authToken.isEmpty()) return;
        showLoading("Exporting this household...");
        executeForSession(() -> {
            try {
                long generation = requestScope.get().generation;
                try (OutputStream output = getContentResolver().openOutputStream(destination, "wt")) {
                    if (output == null) throw new java.io.IOException("File could not be opened.");
                    currentApi().exportHousehold(output, () -> !destroyed && sessionGeneration.accepts(generation));
                }
                postIfActive(() -> {
                    toast("Household records exported.");
                    showHouseholdManagement();
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not export the household", exception));
            }
        });
    }

    private void showCloseHousehold() {
        beginScreen("Close household");
        addBody("Export any records you want first and disconnect the bank. Closing revokes all access. Records remain on the server until the operator completes deletion under the household’s retention policy.");
        EditText password = privateInput("Current password", true);
        addDangerButton("Close this household", () -> {
            String value = password.getText().toString();
            confirmAction("Close this household?", "Everyone in this household will lose access.",
                    () -> runMutation("Closing household...", () -> currentApi().closeHousehold(value), this::showRevokedSession));
        });
        addSecondaryButton("Back to household access", this::showHouseholdManagement);
    }

    private int nextPrivateRequestCode() {
        SharedPreferences device = getSharedPreferences(PREFS, MODE_PRIVATE);
        int code = device.getInt("private_activity_request", 9999) + 1;
        if (code > 65000) code = 10000;
        if (!device.edit().putInt("private_activity_request", code).commit()) {
            throw new IllegalStateException("Could not securely record the request.");
        }
        return code;
    }

    private JSONObject savedBankAttempt() {
        String stored = secureSession().loadBankAttempt(baseUrl, authToken);
        if (stored.isEmpty()) return null;
        try {
            return new JSONObject(stored);
        } catch (org.json.JSONException exception) {
            secureSession().clearBankAttempt();
            return null;
        }
    }

    private void preparePlaidLink(String purpose) {
        showLoading("Preparing bank authorization...");
        executeForSession(() -> {
            try {
                JSONObject attempt = currentApi().startBankLink(purpose);
                postIfActive(() -> openBankAttempt(attempt));
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not start bank authorization", exception));
            }
        });
    }

    private void openBankAttempt(JSONObject response) {
        try {
            int requestCode = nextPrivateRequestCode();
            JSONObject pending = new JSONObject().put("attempt_id", response.getString("attempt_id"))
                    .put("request_code", requestCode);
            if (!secureSession().saveBankAttempt(pending.toString(), baseUrl, authToken)) {
                throw new IllegalStateException("Could not securely record the bank authorization.");
            }
            if (demoMode) {
                beginScreen("Authorize simulated bank");
                addBody("This uses fictional accounts.");
                addButton("Continue", () -> rememberBankResult(pending, "demo-bank-confirmed", "demo-link"));
                addSecondaryButton("Cancel", () -> cancelPendingBankLink(pending));
                return;
            }
            Intent link = plaidLink.createIntent(this, new LinkTokenConfiguration.Builder()
                    .token(response.getString("link_token")).build());
            startActivityForResult(link, requestCode);
        } catch (Exception exception) {
            showError("Could not open bank authorization", exception);
        }
    }

    private void rememberBankResult(JSONObject attempt, String publicToken, String linkSessionId) {
        try {
            attempt.put("public_token", publicToken).put("link_session_id", linkSessionId);
            if (!secureSession().saveBankAttempt(attempt.toString(), baseUrl, authToken)) {
                throw new IllegalStateException("Could not securely save the bank result.");
            }
            finishBankLink(attempt);
        } catch (Exception exception) {
            showError("Could not save bank authorization", exception);
        }
    }

    private void finishBankLink(JSONObject attempt) {
        showLoading("Verifying bank authorization...");
        executeForSession(() -> {
            try {
                currentApi().completeBankLink(attempt.getString("attempt_id"),
                        attempt.optString("public_token"), attempt.optString("link_session_id"));
                postIfActive(() -> {
                    secureSession().clearBankAttempt();
                    refreshData(this::showSettings);
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not verify bank authorization", exception));
            }
        });
    }

    private void cancelPendingBankLink(JSONObject attempt) {
        showLoading("Cancelling bank authorization...");
        executeForSession(() -> {
            try {
                currentApi().cancelBankLink(attempt.getString("attempt_id"));
                postIfActive(() -> {
                    secureSession().clearBankAttempt();
                    showSettings();
                });
            } catch (Exception exception) {
                postIfActive(() -> showError("Could not cancel bank authorization", exception));
            }
        });
    }

    private void maybeSyncOnOpen() {
        if (!foreground || !automaticSyncPending || automaticSyncRunning || bankActionRunning
                || fundActionRunning || summary == null || authToken == null || authToken.isEmpty()) return;
        automaticSyncPending = false;
        if (!(demoMode || BuildConfig.BANK_LINKING_ENABLED) || !bankStatus.optBoolean("enabled")
                || !bankStatus.optBoolean("connected")) return;
        startAutomaticSync(false);
    }

    private void syncPlaidItems() {
        showDashboard();
        startAutomaticSync(true);
    }

    private void startAutomaticSync(boolean force) {
        if (bankActionRunning || automaticSyncRunning) return;
        automaticSyncPending = false;
        bankActionRunning = true;
        automaticSyncRunning = true;
        automaticSyncError = "";
        updateAutomaticSyncIndicator();
        executeForSession(() -> {
            try {
                currentApi().syncBankIfDue(requestMonthId(), force);
                postIfActive(() -> refreshData(() -> {
                    finishAutomaticSync("");
                    // Do not replace a form or navigate away from another page when sync finishes.
                    if ("Dashboard".equals(currentScreen)) showDashboard();
                }, true));
            } catch (Exception exception) {
                postIfActive(() -> {
                    finishAutomaticSync("Bank sync could not finish. Your saved data is still available. "
                            + "Retry, or check Accounts / Settings if your bank needs reconnecting.");
                    handleExpiredSession(exception);
                });
            }
        });
    }

    private void finishAutomaticSync(String error) {
        bankActionRunning = false;
        automaticSyncRunning = false;
        automaticSyncError = error;
        updateAutomaticSyncIndicator();
    }

    private void updateAutomaticSyncIndicator() {
        if (!"Dashboard".equals(currentScreen) || dashboardSyncLabel == null || dashboardSyncNotice == null) return;
        String lastSync = bankStatus.has("last_successful_sync_at")
                ? DashboardText.lastBankSync(bankStatus.optString("last_successful_sync_at", ""), "", ZoneId.systemDefault())
                : DashboardText.lastBankSync(bankStatus.optString("transactions_checked_at", ""),
                        bankStatus.optString("balance_checked_at", ""), ZoneId.systemDefault());
        dashboardSyncLabel.setText((automaticSyncRunning ? "Syncing…  ·  " : "") + lastSync);
        dashboardSyncNotice.removeAllViews();
        if (!automaticSyncError.isEmpty()) {
            TextView notice = mutedText(automaticSyncError);
            notice.setTextColor(COLOR_WARNING_TEXT);
            dashboardSyncNotice.addView(notice);
            Button retry = selectionAction("Retry", false);
            retry.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT));
            retry.setOnClickListener(view -> startAutomaticSync(true));
            dashboardSyncNotice.addView(retry);
        }
    }

    private void requestFreshBankData() {
        if (bankActionRunning) return;
        bankActionRunning = true;
        showLoading(demoMode ? "Requesting a simulated bank update..." : "Asking your bank for a newer bank update. This may take a minute...");
        executeForSession(() -> {
            try {
                BankRefreshStatus result = currentApi().requestFreshBankData(requestMonthId(), status -> postIfActive(() ->
                        showLoading(demoMode ? "Importing fictional bank changes..." : "Importing available changes and checking again shortly. bank transactions can take time to reach Plaid...")));
                postIfActive(() -> {
                    bankActionRunning = false;
                    refreshData(() -> showFreshBankResult(result));
                });
            } catch (Exception exception) {
                postIfActive(() -> {
                    bankActionRunning = false;
                    if (handleExpiredSession(exception)) return;
                    beginScreen("Fresh Bank Data");
                    addStatusCard("The fresh-data check could not finish", userFacingError(exception), COLOR_WARNING_BG, COLOR_WARNING_TEXT);
                    addBody(demoMode ? "A request may already have reached the simulated bank. Retry to check available data." : "A request may already have reached your bank. Retry to check available data without sending another fresh request.");
                    addButton("Retry", this::syncPlaidItems);
                    addSecondaryButton("Accounts / Settings", this::showSettings);
                });
            }
        });
    }

    private void showFreshBankResult(BankRefreshStatus result) {
        beginScreen("Fresh Bank Data");
        String title = result.isChecked() ? "Available data imported"
                : result.isFailed() ? "Fresh request needs attention" : demoMode ? "Demo bank update pending" : "Bank update pending";
        String detail = result.isChecked()
                ? "Imported the latest transactions Plaid has made available. New bank transactions can still take time to appear."
                : result.isFailed() ? result.message
                : "Available data has been imported. Fresh bank transactions may still be on their way. Available data will sync automatically when you reopen the app and a sync is due.";
        if (demoMode && !result.isFailed()) detail = result.isChecked() ? "Imported available fictional bank activity." : "The simulated bank update is pending. Available data will sync automatically when you reopen the app and a sync is due.";
        addStatusCard(title, detail, result.isFailed() ? COLOR_WARNING_BG : COLOR_SURFACE_ALT,
                result.isFailed() ? COLOR_WARNING_TEXT : COLOR_PRIMARY_DARK);
        if (!result.message.isEmpty() && !result.isFailed()) addBody(result.message);
        if (result.isFailed()) addButton("Retry", this::syncPlaidItems);
        addSecondaryButton("Back to dashboard", this::showDashboard);
        addSecondaryButton("Accounts / Settings", this::showSettings);
    }

    private void addCategoryCard(BudgetCategory category) {
        int background = category.isOverspent() ? COLOR_DANGER_BG
                : category.remainingCents == 0 ? COLOR_WARNING_BG : COLOR_SURFACE;
        int textColor = category.isOverspent() ? COLOR_DANGER_TEXT
                : category.remainingCents == 0 ? COLOR_WARNING_TEXT : COLOR_PRIMARY_DARK;
        String status = category.isOverspent()
                ? "Overspent by " + MoneyFormatter.dollars(Math.abs((long) category.remainingCents))
                : category.remainingCents == 0 ? "Fully used" : MoneyFormatter.dollars(category.remainingCents) + " left";
        if (category.reserveFundId != null) status = category.remainingCents == 0 ? "No money saved yet"
                : category.remainingCents < 0 ? "Fund short by " + MoneyFormatter.dollars(Math.abs((long) category.remainingCents))
                : MoneyFormatter.dollars(category.remainingCents) + " saved";
        LinearLayout card = cardLayout(background, COLOR_BORDER);
        card.addView(rowTitle(category.name, categoryIcon(category.name)));
        TextView remaining = displayText(status, 21, textColor, LABEL_FONT);
        remaining.setPadding(0, dp(7), 0, dp(4));
        card.addView(remaining);
        String detail = category.reserveFundId == null
                ? "Spent " + MoneyFormatter.dollars(category.spentCents) + " of " + MoneyFormatter.dollars(category.plannedCents)
                : "Saved balance carries forward · Monthly plan " + MoneyFormatter.dollars(category.plannedCents)
                        + " · Spent " + MoneyFormatter.dollars(category.spentCents);
        card.addView(mutedText(detail));
        makeCardAction(card, category.name + ". " + status + ". " + detail
                + ". Open category.", () -> showCategoryDetail(category.id));
        root.addView(card);
    }

    private void addTransactionButton(TransactionDetail detail) {
        String status = transactionStatusLabel(detail);
        LinearLayout card = cardLayout(detail.needsReview ? COLOR_WARNING_BG : COLOR_SURFACE, COLOR_BORDER);
        TextView name = displayText(detail.transaction.displayName(), 17, COLOR_TEXT, LABEL_FONT);
        card.addView(name);
        TextView amount = displayText(MoneyFormatter.dollars(detail.transaction.amountCents), 23,
                detail.transaction.ignored ? COLOR_MUTED : COLOR_PRIMARY_DARK, LABEL_FONT);
        amount.setPadding(0, dp(4), 0, dp(3));
        card.addView(amount);
        card.addView(mutedText(detail.transaction.occurredOn));
        TextView badge = displayText(status, 13, detail.needsReview ? COLOR_WARNING_TEXT : COLOR_MUTED, LABEL_FONT);
        badge.setPadding(dp(9), dp(4), dp(9), dp(4));
        badge.setBackground(rounded(detail.needsReview ? COLOR_GOLD_BG : COLOR_SURFACE_ALT,
                detail.needsReview ? COLOR_GOLD_BG : COLOR_SURFACE_ALT, 8));
        LinearLayout.LayoutParams badgeParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        badgeParams.topMargin = dp(7);
        card.addView(badge, badgeParams);
        makeCardAction(card, detail.transaction.displayName() + ". "
                + MoneyFormatter.dollars(detail.transaction.amountCents) + ". "
                + detail.transaction.occurredOn + ". " + status + ". Open transaction.",
                () -> showTransactionDetail(detail.transaction.id));
        root.addView(card);
    }

    private String transactionStatusLabel(TransactionDetail detail) {
        if (detail.transaction.ignored) {
            return "ignored";
        }
        if (detail.transaction.reviewed) {
            return "reviewed";
        }
        if (detail.finalCategoryId != null || detail.isSplit()) {
            return "needs final review";
        }
        return detail.transaction.amountCents > 0 ? "choose income, refund or transfer" : "needs category";
    }

    private void addNotificationRow(NotificationEvent notification) {
        String status = notification.severityLabel()
                + " | " + notification.readStateLabel()
                + " | " + blankAsDash(notification.createdAt);
        addSection(notification.title);
        addBody(notification.message);
        addFact("Status", status);
        addFact("Type", notification.eventType);
        if (!notification.isRead()) {
            addButton("Mark read", () -> runMutation(
                    "Marking notification read...",
                    () -> currentApi().markNotificationRead(notification.id),
                    () -> refreshData(this::showNotifications)
            ));
        }
    }

    private void runMutation(String loadingMessage, ThrowingRunnable operation, Runnable onSuccess) {
        String markerKey = uncertainWritesKey();
        String requestId = UUID.randomUUID().toString();
        Set<String> pending = new HashSet<>(preferences().getStringSet(markerKey, new HashSet<>()));
        pending.add(requestId);
        if (!preferences().edit().putStringSet(markerKey, pending).commit()) {
            toast("Could not safely record this update. Please retry.");
            return;
        }
        showLoading(loadingMessage);
        executeForSession(() -> {
            try {
                operation.run();
                clearWriteMarker(markerKey, requestId);
                postIfActive(onSuccess);
            } catch (Exception exception) {
                if (exception instanceof ApiException) {
                    int status = ((ApiException) exception).status;
                    if (status >= 400 && status < 500 && status != 401 && status != 408 && status != 429) {
                        clearWriteMarker(markerKey, requestId);
                    }
                }
                postIfActive(() -> showError("Update failed", exception));
            }
        });
    }

    private String uncertainWritesKey() {
        return "unconfirmed_account_updates:" + baseUrl + ":" + householdId + ":" + currentUserId;
    }

    private void clearWriteMarker(String key, String requestId) {
        Set<String> pending = new HashSet<>(preferences().getStringSet(key, new HashSet<>()));
        pending.remove(requestId);
        preferences().edit().putStringSet(key, pending).commit();
    }

    private void beginScreen(String title) {
        currentScreen = title;
        refreshReminderSetting = null;
        View focus = getCurrentFocus();
        if (focus != null) {
            InputMethodManager keyboard = (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
            if (keyboard != null) {
                keyboard.hideSoftInputFromWindow(focus.getWindowToken(), 0);
            }
        }
        LinearLayout frame = new LinearLayout(this);
        frame.setOrientation(LinearLayout.VERTICAL);
        frame.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        frame.setBackgroundColor(COLOR_BACKGROUND);
        if (demoMode) {
            LinearLayout banner = new LinearLayout(this);
            banner.setOrientation(LinearLayout.HORIZONTAL);
            banner.setGravity(Gravity.CENTER_VERTICAL);
            banner.setPadding(dp(18), dp(4), dp(12), dp(4));
            banner.setBackgroundColor(COLOR_GOLD_BG);
            TextView label = displayText("DEMO DATA", 16, COLOR_GOLD_TEXT, LABEL_FONT);
            label.setContentDescription("Demo data. All account data is fictional.");
            banner.addView(label, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
            Button exit = new Button(this);
            exit.setText("Exit demo");
            exit.setAllCaps(false);
            exit.setTypeface(LABEL_FONT);
            exit.setTextSize(14);
            exit.setTextColor(COLOR_PRIMARY_DARK);
            exit.setMinHeight(dp(48));
            exit.setMinimumHeight(dp(48));
            exit.setPadding(dp(16), dp(8), dp(16), dp(8));
            exit.setStateListAnimator(null);
            exit.setElevation(0);
            exit.setBackgroundTintList(null);
            exit.setBackground(new RippleDrawable(ColorStateList.valueOf(0x33246449),
                    rounded(COLOR_SURFACE_ALT, COLOR_BORDER, 12), null));
            exit.setOnClickListener(view -> leaveDemoMode());
            banner.addView(exit);
            frame.addView(banner);
        }
        ScrollView scrollView = new ScrollView(this);
        scrollView.setFillViewport(true);
        root = new StyledLinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(18), dp(22), dp(18), dp(24));
        scrollView.addView(root);
        frame.addView(scrollView, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(frame);
        TextView heading = new TextView(this);
        heading.setText(title);
        heading.setTextColor(COLOR_PRIMARY_DARK);
        heading.setTextSize(29);
        heading.setTypeface(headingFont);
        heading.setGravity(Gravity.START);
        heading.setPadding(0, 0, 0, dp(4));
        root.addView(heading);
    }

    private void showLoading(String message) {
        beginScreen(getString(R.string.app_name));
        ProgressBar progress = new ProgressBar(this);
        progress.setIndeterminateTintList(ColorStateList.valueOf(COLOR_PRIMARY));
        progress.setContentDescription(message);
        root.addView(progress);
        addStatusCard("One moment", message, COLOR_SURFACE_ALT, COLOR_PRIMARY_DARK);
    }

    private void showError(String context, Exception exception) {
        if (handleExpiredSession(exception)) {
            return;
        }
        beginScreen("Something needs attention");
        addStatusCard(context, userFacingError(exception), COLOR_DANGER_BG, COLOR_DANGER_TEXT);
        if (authToken == null || authToken.isEmpty()) {
            addButton("Log in", () -> showLogin(null));
        }
        addButton("Retry dashboard", () -> refreshData(this::showDashboard));
        addButton("Settings", this::showSettings);
    }

    private void addNav() {
        addSection("Your household");
        addNavRow("Dashboard", this::showDashboard, "Monthly budget", this::showBudget);
        addNavRow("Transactions", () -> showTransactions(false), "Review queue", () -> showTransactions(true));
        addNavRow("Income planning", this::showIncomePlanning, "Bills / paydays", this::showBillsAndPaydays);
        addNavRow("Provision funds", this::showFunds, "Notifications", this::showNotifications);
        addSecondaryButton("Accounts / settings", this::showSettings);
        addSecondaryButton("Refresh household data", () -> {
            showLoading("Refreshing household data...");
            refreshData(this::showDashboard);
        });
    }

    private String navigationIcon(String label) {
        switch (label) {
            case "Dashboard": return "\uD83C\uDFE0";
            case "Monthly budget": return "\uD83D\uDCD2";
            case "Transactions": return "\u21C4";
            case "Review queue": return "\u2713";
            case "Provision funds": return "\uD83C\uDF31";
            case "Bills / paydays": return "\uD83D\uDCC5";
            case "Income planning": return "\uD83C\uDF31";
            default: return "\uD83D\uDD14";
        }
    }

    private void addNavRow(String firstLabel, Runnable firstAction, String secondLabel, Runnable secondAction) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        String[] labels = {firstLabel, secondLabel};
        Runnable[] actions = {firstAction, secondAction};
        for (int i = 0; i < labels.length; i++) {
            Button button = new Button(this);
            button.setText(navigationIcon(labels[i]) + "  " + labels[i]);
            button.setContentDescription(labels[i]);
            button.setAllCaps(false);
            button.setTextSize(14);
            button.setTextColor(COLOR_PRIMARY_DARK);
            button.setBackgroundTintList(null);
            button.setBackground(new RippleDrawable(ColorStateList.valueOf(0x33246449),
                    rounded(COLOR_SURFACE_ALT, COLOR_BORDER, 14), null));
            button.setStateListAnimator(null);
            button.setPadding(dp(8), dp(10), dp(8), dp(10));
            button.setTypeface(LABEL_FONT);
            button.setMinHeight(dp(52));
            Runnable action = actions[i];
            button.setOnClickListener(view -> action.run());
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            params.setMargins(i == 0 ? 0 : dp(4), dp(2), i == 0 ? dp(4) : 0, dp(4));
            row.addView(button, params);
        }
        root.addView(row);
    }

    private void addMetric(String label, String value) {
        addMetricCard(label, value, null);
    }

    private void addFact(String label, String value) {
        TextView textView = new TextView(this);
        textView.setText(label + ": " + value);
        textView.setTextColor(COLOR_MUTED);
        textView.setTextSize(13);
        textView.setPadding(0, dp(2), 0, dp(8));
        root.addView(textView);
    }

    private void addSection(String label) {
        TextView textView = new TextView(this);
        textView.setText(label);
        textView.setTextColor(COLOR_TEXT);
        textView.setTextSize(20);
        textView.setTypeface(headingFont);
        textView.setPadding(0, dp(22), 0, dp(8));
        root.addView(textView);
    }

    private TextView addBody(String body) {
        TextView textView = new TextView(this);
        textView.setText(body);
        textView.setTextColor(COLOR_TEXT);
        textView.setTextSize(15);
        textView.setLineSpacing(dp(2), 1.0f);
        textView.setPadding(0, dp(4), 0, dp(8));
        root.addView(textView);
        return textView;
    }

    private void addWarning(String body) {
        addStatusCard("Heads up", body, COLOR_WARNING_BG, COLOR_WARNING_TEXT);
    }

    private void addButton(String label, Runnable action) {
        addStyledButton(label, COLOR_PRIMARY, 0xFFFFFFFF, action);
    }

    private Button addSecondaryButton(String label, Runnable action) {
        return addStyledButton(label, COLOR_SURFACE_ALT, COLOR_PRIMARY_DARK, action);
    }

    private void addDangerButton(String label, Runnable action) {
        boolean needsConfirmation = label.startsWith("Remove") || label.startsWith("Archive")
                || label.startsWith("Ignore");
        addStyledButton(label, COLOR_DANGER_BG, COLOR_DANGER_TEXT, needsConfirmation ? () -> {
            String message = label.startsWith("Archive")
                    ? "History will be preserved. This entry will no longer be available for new assignments."
                    : label.startsWith("Ignore")
                    ? "This transaction will stay in history and stop counting toward budget spending."
                    : "This removes the saved entry or assignment from your household plan. Budget totals will refresh.";
            new AlertDialog.Builder(this).setTitle(label + "?").setMessage(message)
                    .setNegativeButton("Cancel", null)
                    .setPositiveButton("Confirm", (dialog, which) -> action.run()).show();
        } : action);
    }

    private Button addStyledButton(String label, int backgroundColor, int textColor, Runnable action) {
        Button button = styledButton(label, backgroundColor, textColor, action);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
        );
        params.setMargins(0, dp(4), 0, dp(8));
        root.addView(button, params);
        return button;
    }

    private Button styledButton(String label, int backgroundColor, int textColor, Runnable action) {
        Button button = new Button(this);
        button.setAllCaps(false);
        button.setText(label);
        button.setTextColor(textColor);
        button.setTextSize(15);
        button.setTypeface(LABEL_FONT);
        button.setGravity(Gravity.CENTER);
        button.setPadding(dp(14), dp(10), dp(14), dp(10));
        button.setMinHeight(dp(52));
        button.setBackgroundTintList(null);
        button.setBackground(new RippleDrawable(ColorStateList.valueOf(0x33246449),
                rounded(backgroundColor, backgroundColor, 14), null));
        button.setStateListAnimator(null);
        button.setOnClickListener(view -> action.run());
        return button;
    }

    private void addCheckInStreakCard(CheckInStreak streak, LocalDate today) {
        LinearLayout card = cardLayout(COLOR_PRIMARY_DARK, COLOR_PRIMARY_DARK);
        LinearLayout top = new LinearLayout(this);
        top.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout words = new LinearLayout(this);
        words.setOrientation(LinearLayout.VERTICAL);
        TextView label = smallLabel("A little check-in. A stronger habit.");
        label.setTextColor(0xFFDAEADC);
        label.setAllCaps(false);
        words.addView(label);
        TextView current = displayText("\uD83D\uDD25 " + streak.days + "-day streak", 28, 0xFFFFF5DF, headingFont);
        current.setContentDescription("Budget check-in streak: " + streak.days + (streak.days == 1 ? " day" : " days"));
        current.setPadding(0, dp(4), 0, dp(6));
        words.addView(current);
        top.addView(words, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        // At large font sizes give the words the full width; the art is decorative.
        if (getResources().getConfiguration().fontScale <= 1.3f) {
            top.addView(new HouseholdIllustrationView(this, false), new LinearLayout.LayoutParams(dp(76), dp(82)));
        }
        card.addView(top);
        TextView best = displayText("\uD83C\uDFC6 Personal best: " + streak.bestDays
                + (streak.bestDays == 1 ? " day" : " days"), 14, COLOR_GOLD_TEXT, LABEL_FONT);
        best.setContentDescription("Personal best: " + streak.bestDays + (streak.bestDays == 1 ? " day" : " days"));
        best.setPadding(dp(10), dp(7), dp(10), dp(7));
        best.setBackground(rounded(COLOR_GOLD_BG, COLOR_GOLD_BG, 10));
        card.addView(best, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        TextView encouragement = mutedText(EncouragementMessages.forDate(today));
        encouragement.setTextColor(0xFFEBF3E9);
        encouragement.setTextSize(15);
        encouragement.setPadding(0, dp(12), 0, 0);
        card.addView(encouragement);
        root.addView(card);
    }

    private void addAllCaughtUpCard(Runnable action) {
        LinearLayout card = cardLayout(COLOR_GOLD_BG, 0xFFE0C890);
        card.addView(new HouseholdIllustrationView(this, true),
                new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(82)));
        TextView title = displayText("All caught up!", 25, COLOR_PRIMARY_DARK, headingFont);
        title.setGravity(Gravity.CENTER);
        card.addView(title);
        TextView body = mutedText("No transactions waiting for review. Enjoy that clear-queue feeling.");
        body.setTextColor(COLOR_GOLD_TEXT);
        body.setGravity(Gravity.CENTER);
        body.setPadding(0, dp(6), 0, 0);
        card.addView(body);
        if (action != null) makeCardAction(card,
                "Transaction review. All caught up. No transactions waiting for review. Open transaction review.", action);
        root.addView(card);
    }

    private TextView displayText(String value, int size, int color, Typeface font) {
        TextView text = new TextView(this);
        text.setText(value);
        text.setTextSize(size);
        text.setTextColor(color);
        text.setTypeface(font);
        return text;
    }

    private String categoryIcon(String name) {
        String text = name.toLowerCase(java.util.Locale.ROOT);
        if (text.matches(".*(eating|dining|restaurant).*")) return "\uD83C\uDF7D\uFE0F";
        if (text.matches(".*(food|grocer).*")) return "\uD83D\uDED2";
        if (text.matches(".*(transport|gas|fuel|auto|car ).*")) return "\uD83D\uDE97";
        if (text.matches(".*(home|hous|rent|mortgage|utilit).*")) return "\uD83C\uDFE0";
        if (text.matches(".*(saving|emergency).*")) return "\uD83C\uDF31";
        if (text.matches(".*(giving|gift|charit|donat).*")) return "\uD83C\uDF81";
        if (text.matches(".*(child|school|educat).*")) return "\uD83D\uDCDA";
        if (text.matches(".*(health|medical|insur).*")) return "\uD83D\uDEE1";
        if (text.matches(".*(fun|music|entertain).*")) return "\uD83C\uDFB5";
        return "\uD83D\uDD16";
    }

    private LinearLayout rowTitle(String label, String icon) {
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        TextView graphic = displayText(icon, 20, COLOR_PRIMARY_DARK, Typeface.DEFAULT);
        graphic.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        graphic.setGravity(Gravity.CENTER);
        graphic.setBackground(rounded(COLOR_SURFACE_ALT, COLOR_SURFACE_ALT, 12));
        row.addView(graphic, new LinearLayout.LayoutParams(dp(40), dp(40)));
        TextView text = displayText(label, 17, COLOR_TEXT, LABEL_FONT);
        text.setPadding(dp(10), 0, 0, 0);
        row.addView(text, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        return row;
    }

    private void addIconSection(String label, String icon) {
        LinearLayout row = rowTitle(label, icon);
        row.setPadding(0, dp(18), 0, dp(8));
        root.addView(row);
    }

    private void makeCardAction(LinearLayout card, String description, Runnable action) {
        card.setOnClickListener(view -> action.run());
        card.setFocusable(true);
        card.setForeground(new RippleDrawable(ColorStateList.valueOf(0x24236B4E),
                null, rounded(0xFFFFFFFF, 0xFFFFFFFF, 18)));
        card.setContentDescription(description);
        card.setAccessibilityDelegate(new View.AccessibilityDelegate() {
            @Override
            public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
                super.onInitializeAccessibilityNodeInfo(host, info);
                info.setClassName(Button.class.getName());
            }
        });
        for (int i = 0; i < card.getChildCount(); i++) {
            card.getChildAt(i).setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS);
        }
    }

    private LinearLayout addMetricCard(String label, String value, String detail) {
        LinearLayout card = cardLayout(COLOR_SURFACE, COLOR_BORDER);
        TextView labelView = smallLabel(label);
        card.addView(labelView);
        TextView valueView = new TextView(this);
        valueView.setText(value);
        valueView.setTextColor(COLOR_TEXT);
        valueView.setTextSize(22);
        valueView.setTypeface(LABEL_FONT);
        valueView.setPadding(0, dp(2), 0, detail == null ? 0 : dp(4));
        card.addView(valueView);
        if (detail != null && !detail.trim().isEmpty()) {
            TextView detailView = mutedText(detail);
            card.addView(detailView);
        }
        root.addView(card);
        return card;
    }

    private LinearLayout addHeroCard(String label, String value, String detail) {
        return addHeroCard(label, value, detail, COLOR_SURFACE_ALT, COLOR_PRIMARY_DARK);
    }

    private LinearLayout addHeroCard(String label, String value, String detail, int backgroundColor, int textColor) {
        LinearLayout card = cardLayout(backgroundColor,
                backgroundColor == COLOR_SURFACE_ALT ? 0xFFBFD5C8 : backgroundColor);
        TextView labelView = smallLabel(label);
        labelView.setTextColor(textColor);
        card.addView(labelView);
        TextView valueView = new TextView(this);
        valueView.setText(value);
        valueView.setTextColor(textColor);
        valueView.setTextSize(34);
        valueView.setTypeface(LABEL_FONT);
        valueView.setPadding(0, dp(2), 0, dp(8));
        card.addView(valueView);
        if (detail != null && !detail.trim().isEmpty()) {
            TextView detailView = mutedText(detail);
            card.addView(detailView);
        }
        root.addView(card);
        return card;
    }

    private LinearLayout addStatusCard(String title, String body, int backgroundColor, int textColor) {
        LinearLayout card = cardLayout(backgroundColor, backgroundColor);
        TextView titleView = new TextView(this);
        titleView.setText(title);
        titleView.setTextColor(textColor);
        titleView.setTextSize(16);
        titleView.setTypeface(headingFont);
        card.addView(titleView);
        TextView bodyView = new TextView(this);
        bodyView.setText(body);
        bodyView.setTextColor(textColor);
        bodyView.setTextSize(15);
        bodyView.setLineSpacing(dp(2), 1.0f);
        bodyView.setPadding(0, dp(4), 0, 0);
        card.addView(bodyView);
        root.addView(card);
        return card;
    }

    private void addProgressCard(String title, String value, int progressPercent, String detail) {
        addProgressCard(title, value, progressPercent, detail, null);
    }

    private void addProgressCard(String title, String value, int progressPercent, String detail, Runnable action) {
        LinearLayout card = cardLayout(COLOR_SURFACE, COLOR_BORDER);
        TextView titleView = smallLabel(action == null ? title : title + "  \u203A");
        card.addView(titleView);
        TextView valueView = new TextView(this);
        valueView.setText(value);
        valueView.setTextColor(COLOR_TEXT);
        valueView.setTextSize(20);
        valueView.setTypeface(LABEL_FONT);
        valueView.setPadding(0, dp(2), 0, dp(8));
        card.addView(valueView);
        ProgressBar progressBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progressBar.setMax(100);
        progressBar.setProgress(Math.max(0, Math.min(100, progressPercent)));
        progressBar.setProgressTintList(ColorStateList.valueOf(COLOR_PRIMARY));
        progressBar.setProgressBackgroundTintList(ColorStateList.valueOf(0xFFE1E8E3));
        LinearLayout.LayoutParams progressParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                dp(10)
        );
        progressParams.setMargins(0, 0, 0, dp(8));
        progressBar.setLayoutParams(progressParams);
        card.addView(progressBar);
        if (detail != null && !detail.trim().isEmpty()) {
            card.addView(mutedText(detail));
        }
        if (action != null) {
            card.setOnClickListener(view -> action.run());
            card.setFocusable(true);
            card.setForeground(new RippleDrawable(ColorStateList.valueOf(0x24236B4E),
                    null, rounded(0xFFFFFFFF, 0xFFFFFFFF, 14)));
            card.setContentDescription(title + ". " + value + ". "
                    + (detail == null ? "" : detail + " ") + "Open transaction review.");
            card.setAccessibilityDelegate(new View.AccessibilityDelegate() {
                @Override
                public void onInitializeAccessibilityNodeInfo(View host, AccessibilityNodeInfo info) {
                    super.onInitializeAccessibilityNodeInfo(host, info);
                    info.setClassName(Button.class.getName());
                }
            });
            for (int i = 0; i < card.getChildCount(); i++) {
                card.getChildAt(i).setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS);
            }
        }
        root.addView(card);
    }

    private LinearLayout cardLayout(int backgroundColor, int strokeColor) {
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(16), dp(14), dp(16), dp(14));
        card.setBackground(rounded(backgroundColor, strokeColor, 18));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
        );
        params.setMargins(0, dp(6), 0, dp(10));
        card.setLayoutParams(params);
        return card;
    }

    private TextView smallLabel(String label) {
        TextView textView = new TextView(this);
        textView.setText(label);
        textView.setTextColor(COLOR_MUTED);
        textView.setTextSize(12);
        textView.setTypeface(LABEL_FONT);
        textView.setLetterSpacing(0.03f);
        textView.setAllCaps(false);
        return textView;
    }

    private TextView mutedText(String body) {
        TextView textView = new TextView(this);
        textView.setText(body);
        textView.setTextColor(COLOR_MUTED);
        textView.setTextSize(14);
        textView.setLineSpacing(dp(2), 1.0f);
        return textView;
    }

    private EditText moneyInput(String hint, int cents) {
        EditText input = new EditText(this);
        input.setHint(hint);
        input.setSingleLine(true);
        input.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL);
        if (cents != 0) {
            input.setText(MoneyFormatter.dollarsWithoutSymbol(cents));
        }
        root.addView(input);
        return input;
    }

    private Spinner categorySpinner() {
        Spinner spinner = new Spinner(this);
        List<BudgetCategory> available = BudgetScreenState.sortedCategoryChoices(summary == null ? null : summary.categories);
        spinner.setTag(available);
        spinner.setContentDescription("Budget category");
        ArrayList<String> labels = new ArrayList<>();
        labels.add("Choose a category...");
        for (BudgetCategory category : available) {
            labels.add(category.name + " (" + MoneyFormatter.dollars(category.remainingCents) + " left)");
        }
        ArrayAdapter<String> adapter = new ArrayAdapter<>(this, android.R.layout.simple_spinner_item, labels);
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        spinner.setAdapter(adapter);
        spinner.setSelection(0);
        return spinner;
    }

    private BudgetCategory selectedCategory(Spinner spinner) {
        return BudgetScreenState.categoryChoice(spinnerCategories(spinner), spinner.getSelectedItemPosition());
    }

    @SuppressWarnings("unchecked")
    private List<BudgetCategory> spinnerCategories(Spinner spinner) {
        return (List<BudgetCategory>) spinner.getTag();
    }

    private List<Integer> splitAmounts(List<int[]> splits) {
        ArrayList<Integer> amounts = new ArrayList<>();
        for (int[] split : splits) {
            amounts.add(split[1]);
        }
        return amounts;
    }

    private boolean isIsoDate(String value) {
        try {
            LocalDate.parse(value);
            return true;
        } catch (Exception exception) {
            return false;
        }
    }

    private String userFacingError(Exception exception) {
        if (exception == null) {
            return "Unknown error.";
        }
        String message = exception.getMessage() == null ? exception.toString() : exception.getMessage();
        if (message.contains("Login required") || message.contains("Authentication required")) {
            return "Session expired or login is required. Please log in again.";
        }
        if (message.contains("Plaid Sandbox is not configured")) {
            return "Plaid Sandbox is not configured on the backend.";
        }
        if (message.contains("No upcoming payday configured")) {
            return "The cash forecast needs an upcoming payday. Add a schedule in Settings or a one-time payday in Bills and Paydays.";
        }
        if (message.contains("No active category") || message.contains("not part of budget month")) {
            return "Choose an active budget category for this month.";
        }
        if (message.contains("Split amounts must equal") || message.contains("Split total must equal")) {
            return "Split total must equal the transaction amount.";
        }
        if (message.contains("Category must belong") && message.contains("active")) {
            return "That archived or unavailable category cannot be used for this action.";
        }
        return message;
    }

    private boolean handleExpiredSession(Exception exception) {
        if (exception instanceof ApiException && ((ApiException) exception).status == 401) {
            if (demoMode) { handleDemoExpired(); return true; }
            clearSession();
            showLogin("Your session expired. Log in again to load your household data.");
            return true;
        }
        return false;
    }

    private void setSpinnerToCategory(Spinner spinner, int categoryId) {
        List<BudgetCategory> choices = spinnerCategories(spinner);
        for (int i = 0; i < choices.size(); i++) {
            if (choices.get(i).id == categoryId) {
                spinner.setSelection(i + 1);
                return;
            }
        }
        spinner.setSelection(0);
    }

    private String describeCategory(Integer categoryId) {
        if (categoryId == null) {
            return "Uncategorized";
        }
        BudgetCategory category = BudgetScreenState.findCategory(categoryId, summary == null ? null : summary.categories);
        return category == null ? "Category #" + categoryId : category.name;
    }

    private String blankAsDash(String value) {
        return value == null || value.isEmpty() ? "-" : value;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private GradientDrawable rounded(int backgroundColor, int strokeColor, int radiusDp) {
        GradientDrawable drawable = new GradientDrawable();
        drawable.setColor(backgroundColor);
        drawable.setCornerRadius(dp(radiusDp));
        drawable.setStroke(dp(1), strokeColor);
        return drawable;
    }

    private int recordDailyStreak(String lastDateKey, String streakKey) {
        String scope = baseUrl + ":" + householdId + ":" + currentUserId + ":";
        lastDateKey = scope + lastDateKey;
        streakKey = scope + streakKey;
        SharedPreferences prefs = preferences();
        String today = LocalDate.now().toString();
        String lastDate = prefs.getString(lastDateKey, "");
        int currentStreak = prefs.getInt(streakKey, 0);
        if (today.equals(lastDate)) {
            return currentStreak;
        }
        int nextStreak;
        try {
            LocalDate last = LocalDate.parse(lastDate);
            nextStreak = last.plusDays(1).equals(LocalDate.parse(today)) ? currentStreak + 1 : 1;
        } catch (Exception exception) {
            nextStreak = 1;
        }
        prefs.edit()
                .putString(lastDateKey, today)
                .putInt(streakKey, nextStreak)
                .apply();
        return nextStreak;
    }

    private CheckInStreak recordBudgetCheckInStreak(LocalDate today) {
        // Keep the existing scope and keys so an app update preserves each person's streak.
        String scope = baseUrl + ":" + householdId + ":" + currentUserId + ":";
        SharedPreferences prefs = preferences();
        String previousDate = prefs.getString(scope + PREF_LAST_BUDGET_CHECK_DATE, "");
        int previousDays = prefs.getInt(scope + PREF_BUDGET_CHECK_STREAK, 0);
        int previousBest = prefs.getInt(scope + PREF_BEST_BUDGET_CHECK_STREAK, 0);
        CheckInStreak streak = CheckInStreak.record(today, previousDate, previousDays, previousBest);
        prefs.edit()
                .putString(scope + PREF_LAST_BUDGET_CHECK_DATE, today.toString())
                .putInt(scope + PREF_BUDGET_CHECK_STREAK, streak.days)
                .putInt(scope + PREF_BEST_BUDGET_CHECK_STREAK, streak.bestDays)
                .apply();
        String achievement = CelebrationPolicy.streakMessage(today, previousDate, previousDays, previousBest, streak);
        if (achievement != null) {
            LinearLayout achievementScreen = root;
            achievementScreen.post(() -> {
                if (!destroyed && root == achievementScreen) celebrate(achievement, true);
            });
        }
        return streak;
    }

    private String celebrationPreferenceKey() {
        return baseUrl + ":" + householdId + ":" + currentUserId + ":" + PREF_CELEBRATIONS;
    }

    private void celebrate(String message, boolean milestone) {
        toast(message);
        if (preferences().getBoolean(celebrationPreferenceKey(), true)) {
            CelebrationOverlay.show(this, milestone);
        }
    }

    private void showReviewReward(CelebrationPolicy.Reward reward, String savedMessage) {
        if (reward == CelebrationPolicy.Reward.QUEUE_CLEARED) {
            celebrate("All caught up! Every waiting transaction is reviewed.", true);
        } else if (reward == CelebrationPolicy.Reward.SMALL) {
            celebrate(savedMessage, false);
        }
    }

    private void addCelebrationSetting() {
        addSection("Make it yours");
        CheckBox animations = new CheckBox(this);
        animations.setText("Celebrate my progress");
        SharedPreferences prefs = preferences();
        String key = celebrationPreferenceKey();
        animations.setChecked(prefs.getBoolean(key, true));
        animations.setOnCheckedChangeListener((button, enabled) -> prefs.edit().putBoolean(key, enabled).apply());
        root.addView(animations);
        addBody("Checkmarks, sparkles, and fireworks for your wins. Turn off for quiet celebrations. "
                + "Also follows your phone's animation setting. Saved for you on this device.");
    }

    private int recordReviewClearStreakIfCleared() {
        if (!reviewQueue.isEmpty()) {
            return 0;
        }
        return recordDailyStreak(PREF_LAST_REVIEW_CLEAR_DATE, PREF_REVIEW_CLEAR_STREAK);
    }

    private int reviewProgressPercent() {
        if (transactions.isEmpty()) {
            return reviewQueue.isEmpty() ? 100 : 0;
        }
        int reviewedOrCategorized = Math.max(0, transactions.size() - reviewQueue.size());
        return Math.round((reviewedOrCategorized * 100f) / Math.max(1, transactions.size()));
    }

    private String reviewProgressValue() {
        if (transactions.isEmpty()) {
            return reviewQueue.isEmpty() ? "Nothing waiting" : reviewQueue.size() + " to review";
        }
        int reviewedOrCategorized = Math.max(0, transactions.size() - reviewQueue.size());
        return reviewedOrCategorized + " of " + transactions.size() + " handled";
    }

    private String reviewProgressDetail() {
        if (reviewQueue.isEmpty()) {
            return "Everything waiting for review is handled. Nicely done!";
        }
        return reviewQueue.size() + " quick decision" + (reviewQueue.size() == 1 ? "" : "s")
                + " left before the queue is clear.";
    }

    private void toast(String message) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show();
    }

    private final class StyledLinearLayout extends LinearLayout {
        private StyledLinearLayout(Activity context) {
            super(context);
        }

        @Override
        public void addView(View child) {
            styleLooseChild(child);
            super.addView(child);
        }

        @Override
        public void addView(View child, int index) {
            styleLooseChild(child);
            super.addView(child, index);
        }

        @Override
        public void addView(View child, ViewGroup.LayoutParams params) {
            styleLooseChild(child);
            super.addView(child, params);
        }
    }

    private void styleLooseChild(View child) {
        if (child instanceof EditText) {
            EditText editText = (EditText) child;
            if (editText.getId() == View.NO_ID && editText.getHint() != null) {
                editText.setId(View.generateViewId());
                TextView label = smallLabel(editText.getHint().toString());
                label.setLabelFor(editText.getId());
                label.setPadding(0, dp(8), 0, dp(2));
                root.addView(label);
            }
            editText.setTextColor(COLOR_TEXT);
            editText.setHintTextColor(COLOR_MUTED);
            editText.setTextSize(15);
            editText.setPadding(dp(14), 0, dp(14), 0);
            editText.setMinHeight(dp(54));
            editText.setBackground(rounded(COLOR_SURFACE, COLOR_BORDER, 12));
            ensureBlockMargins(editText, dp(4), dp(8));
            return;
        }
        if (child instanceof Spinner) {
            child.setBackground(rounded(COLOR_SURFACE, COLOR_BORDER, 12));
            child.setPadding(dp(10), 0, dp(10), 0);
            child.setMinimumHeight(dp(54));
            ensureBlockMargins(child, dp(4), dp(8));
            return;
        }
        if (child instanceof CheckBox) {
            CheckBox checkBox = (CheckBox) child;
            checkBox.setTextColor(COLOR_TEXT);
            checkBox.setTextSize(15);
            checkBox.setButtonTintList(ColorStateList.valueOf(COLOR_PRIMARY));
            ensureBlockMargins(checkBox, dp(4), dp(8));
        }
    }

    private void ensureBlockMargins(View view, int top, int bottom) {
        ViewGroup.LayoutParams rawParams = view.getLayoutParams();
        LinearLayout.LayoutParams params;
        if (rawParams instanceof LinearLayout.LayoutParams) {
            params = (LinearLayout.LayoutParams) rawParams;
        } else {
            params = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT
            );
        }
        params.setMargins(params.leftMargin, top, params.rightMargin, bottom);
        view.setLayoutParams(params);
    }

    private interface ThrowingRunnable {
        void run() throws Exception;
    }

    private static final class SimpleTextWatcher implements TextWatcher {
        private final Runnable afterChanged;

        private SimpleTextWatcher(Runnable afterChanged) {
            this.afterChanged = afterChanged;
        }

        @Override
        public void beforeTextChanged(CharSequence s, int start, int count, int after) {
        }

        @Override
        public void onTextChanged(CharSequence s, int start, int before, int count) {
        }

        @Override
        public void afterTextChanged(Editable s) {
            afterChanged.run();
        }
    }
}
