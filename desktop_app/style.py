"""Shared visual tokens and Qt stylesheet for the desktop shell."""

DARK_TOKENS = {
    "background": "#10151d",
    "surface": "#19222e",
    "elevated": "#222e3c",
    "border": "#344252",
    "text": "#f2f5f8",
    "muted": "#a1afbf",
    "accent": "#719ad4",
    "accent_hover": "#85abe0",
    "success": "#5fbe9b",
    "warning": "#d8ad6a",
    "error": "#df8186",
    "error_surface": "#38272e",
    "button": "#2a3c51",
    "button_hover": "#344b64",
    "button_pressed": "#223246",
}

TEMPLATE = """
QWidget { color:@text@; font-family:'Segoe UI Variable','Segoe UI'; font-size:14px; }
QMainWindow, QWidget#appRoot { background:@background@; }
QWidget#scrollPage, QWidget#scrollViewport { background:@background@; }
QFrame[role='card'] { background:@surface@; border:1px solid @border@; border-radius:12px; }
QWidget#reviewFormViewport, QWidget#reviewFormFields { background:@surface@; }
QFrame[role='elevated'] { background:@elevated@; border:1px solid @border@; border-radius:12px; }
QFrame[role='mode'] { background:@elevated@; border:1px solid @border@; border-radius:10px; }
QFrame[role='errorBanner'] { background:@error_surface@; border:1px solid @error@; border-radius:9px; }
QLabel[role='title'] { font-size:26px; font-weight:700; }
QLabel[role='subtitle'] { color:@muted@; font-size:12px; }
QLabel[role='section'] { font-size:17px; font-weight:650; }
QLabel[role='eyebrow'] { color:@muted@; font-size:11px; font-weight:650; }
QLabel[role='value'] { font-size:16px; font-weight:600; }
QLabel[role='diagnosticMetric'] { font-size:23px; font-weight:700; }
QFrame#liveStatusCard QLabel[role='value'] { font-size:14px; }
QLabel[role='body'] { color:@muted@; font-size:13px; }
QLabel#characterCardName { font-size:16px; font-weight:600; }
QLabel#characterCardDetails { font-size:12px; }
QLabel[role='quote'] { font-size:24px; font-weight:550; }
QLabel[role='badge'] { background:@elevated@; border:1px solid @border@; border-radius:10px; padding:4px 9px; font-size:11px; font-weight:700; }
QLabel[role='badge'][tone='success'] { color:@success@; }
QLabel[role='badge'][tone='warning'] { color:@warning@; }
QLabel[role='badge'][tone='error'] { color:@error@; }
QLabel[role='badge'][tone='muted'] { color:@muted@; }
QLabel[role='sessionStatus'] { background:@surface@; border:1px solid @border@; border-radius:10px;
                             padding:4px 9px; font-size:11px; font-weight:700; color:@muted@; }
QLabel[role='sessionStatus'][tone='success'] { background:@surface@; color:@success@; border-color:@success@; }
QLabel[role='sessionStatus'][tone='warning'] { color:@warning@; }
QLabel[role='sessionStatus'][tone='error'] { color:@error@; }
QLabel#notificationText[tone='error'] { font-weight:650; }
QLabel[role='sessionParameter'] { background:@surface@; border:1px solid @border@; border-radius:9px;
                                  padding:3px 8px; font-size:12px; font-weight:600; }
QLabel[role='sessionParameter'][tagIcon='true'] { padding-left:27px; }
QLabel[role='sessionParameter'][tone='error'] { color:@error@; border-color:@error@; background:@error_surface@; }
QToolButton#activeGameChip { background:@elevated@; color:@text@; border:1px solid @border@;
                            border-radius:10px; padding:5px 11px; font-size:14px; font-weight:600; }
QToolButton#activeGameChip:hover, QToolButton#activeGameChip:focus { background:@surface@; border-color:@accent@; }
QLabel[role='status'][tone='success'] { color:@success@; font-size:12px; }
QLabel[role='status'][tone='warning'] { color:@warning@; font-size:12px; }
QLabel[role='status'][tone='error'] { color:@error@; font-size:12px; }
QLabel[role='status'][tone='muted'] { color:@muted@; font-size:12px; }
QLabel[role='metric'] { font-size:14px; font-weight:600; }
QLabel[role='small'] { color:@muted@; font-size:12px; }
QLabel[role='would'] { color:@accent@; font-size:12px; }
QTabWidget::pane { border:none; background:@background@; }
QTabBar { background:@background@; }
QTabBar::tab { background:@background@; color:@muted@; border:none; border-radius:8px;
               min-height:32px; padding:0 20px; margin-right:5px; font-weight:600; }
QTabBar::tab:selected { background:@elevated@; color:@text@; }
QTabBar::tab:hover:!selected { background:@surface@; color:@text@; }
QTabBar[innerTabs='true']::tab { margin-right:4px; padding:0 12px; min-height:30px; }
QTabBar[innerTabs='true']::tab:selected { background:@accent@; color:@accent_text@; }
QWidget#cachePage QTableView { background:@surface@; alternate-background-color:@background@;
    border:1px solid @border@; border-radius:7px; selection-background-color:@accent@;
    selection-color:@accent_text@; }
QWidget#cachePage QTableView::item { padding:0 5px; border:0; border-radius:0; }
QWidget#cachePage QTableView::item:selected { background:@accent@; color:@accent_text@; }
QWidget#cachePage QHeaderView, QWidget#cachePage QHeaderView::section {
    background:@elevated@; color:@text@; border:0; }
QWidget#cachePage QHeaderView::section { padding:6px; font-weight:600; }
QWidget#cachePage QScrollBar:horizontal { height:9px; background:@background@; }
QWidget#cachePage QScrollBar::handle:horizontal { background:@border@; border-radius:4px; min-width:30px; }
QWidget#cachePage QScrollBar::add-line, QWidget#cachePage QScrollBar::sub-line { width:0; height:0; }
QWidget#cachePage QScrollBar::add-page, QWidget#cachePage QScrollBar::sub-page { background:@background@; }
QToolButton#characterMore { background:@elevated@; color:@text@; border:1px solid @border@;
                           border-radius:7px; font-size:20px; font-weight:650; }
QToolButton#characterMore:hover { border-color:@accent@; }
QToolButton#characterMore::menu-indicator { image:none; width:0; }
QPushButton { background:@button@; border:1px solid @border@; border-radius:8px; padding:6px 12px; font-weight:600; }
QPushButton:hover { background:@button_hover@; }
QPushButton:pressed { background:@button_pressed@; }
QPushButton:disabled { color:@muted@; background:@surface@; }
QPushButton[role='primary'] { background:@accent@; color:@accent_text@; border:1px solid @accent@;
                              font-size:15px; font-weight:650; border-radius:8px; min-height:32px; }
QPushButton[role='primary']:hover { background:@accent_hover@; }
QPushButton[role='primary']:pressed { background:@accent@; }
QPushButton[role='danger'] { background:@error@; color:@error_text@; border:1px solid @error@;
                             font-size:15px; font-weight:650; border-radius:8px; min-height:32px; }
QPushButton[role='danger']:hover { background:@error_hover@; }
QPushButton[role='danger']:pressed { background:@error_pressed@; }
QPushButton#headerStop { min-height:20px; padding:5px 10px; }
QLineEdit, QComboBox { background:@background@; border:1px solid @border@; border-radius:7px;
                       min-height:29px; padding:3px 9px; selection-background-color:@accent@; }
QLineEdit:focus, QComboBox:focus { border:1px solid @accent@; }
QPlainTextEdit { background:@log_surface@; border:1px solid @border@; border-radius:8px;
                 font-family:Consolas; font-size:12px; padding:10px; }
QCheckBox { spacing:9px; }
QCheckBox::indicator { width:32px; height:18px; border:1px solid @border@;
                       border-radius:9px; background:@button@; }
QCheckBox::indicator:checked { background:@accent@; border-color:@accent@; }
QScrollArea { border:none; }
QScrollBar:vertical { width:9px; background:@background@; }
QScrollBar::handle:vertical { background:@border@; border-radius:4px; min-height:30px; }
QScrollArea#diagnosticsScroll QScrollBar::handle:vertical:disabled { background:transparent; }
QScrollArea#diagnosticsScroll QScrollBar::add-line:vertical,
QScrollArea#diagnosticsScroll QScrollBar::sub-line:vertical { height:0; border:0; background:transparent; image:none; }
"""


DARK_TOKENS.update(error_text='#10151d',success_text='#10151d',accent='#6B50C7',accent_hover='#7963D1',accent_text='#FFFFFF',log_surface='#0d1219',error_hover='#e89398',error_pressed='#c87076')
LIGHT_TOKENS = dict(DARK_TOKENS,background='#F7F8FA',surface='#FFFFFF',elevated='#F3EFFC',
    text='#1B2028',muted='#687586',border='#E4E7ED',accent='#6B50C7',accent_hover='#5940B4',
    accent_text='#FFFFFF',error_text='#FFFFFF',success_text='#FFFFFF',success='#21735C',warning='#90600D',error='#B93840',error_surface='#FFF1F2',
    button='#FFFFFF',button_hover='#F3EFFC',button_pressed='#E9E2F8',log_surface='#FFFFFF',
    error_hover='#A52A32',error_pressed='#92232A')
TEMPLATE += """
QDialog, QMessageBox { background:@surface@; }
QComboBox QAbstractItemView { color:@text@; background:@surface@; selection-background-color:@elevated@; selection-color:@text@; }
QToolTip { color:@text@; background:@surface@; border:1px solid @border@; }
QToolButton[role='voiceEdit'] { background:@elevated@; border:1px solid @border@; border-radius:8px; }
QToolButton[role='voiceEdit']:hover { border-color:@accent@; }
QToolButton[role='settingsLink'] { background:@elevated@; border:1px solid @border@; border-radius:7px;
                            font-family:'Segoe UI Symbol','Segoe UI'; font-size:19px; }
QToolButton[role='settingsLink']:hover, QToolButton[role='settingsLink']:focus { border-color:@accent@; }
QPushButton[role='quiet'] { background:transparent; padding:6px 10px; font-size:12px; font-weight:500; }
QPushButton[role='quiet']:hover { background:@elevated@; }
QToolButton#diagnosticTools { background:transparent; border:1px solid transparent;
                              border-radius:7px; padding:4px 8px; font-size:13px; }
QToolButton#diagnosticTools:hover { background:@elevated@; }
QPushButton:focus, QToolButton:focus { border-color:@accent@; }
"""

# Scope the compact controls to settings and dialogs. The main screen keeps its own hierarchy.
TEMPLATE += """
QWidget[settingsSurface='true'] QLabel[role='secondary'] { color:@muted@; font-size:12px; }
QWidget[settingsSurface='true'] QLineEdit, QWidget[settingsSurface='true'] QComboBox,
QInputDialog QLineEdit, QInputDialog QComboBox { min-height:24px; padding:3px 8px; }
QWidget[settingsSurface='true'] QComboBox { padding-right:26px; }
QWidget[settingsSurface='true'] QComboBox::drop-down { subcontrol-origin:padding; width:24px; border:none; }
ScrollSafeComboBox::down-arrow { image:none; }
QWidget[settingsSurface='true'] QPlainTextEdit { background:@background@; font-family:'Segoe UI Variable','Segoe UI';
                                                font-size:14px; padding:6px 8px; }
QWidget[settingsSurface='true'] QPlainTextEdit:focus { border-color:@accent@; }
QWidget[settingsSurface='true'] QPushButton[role='settingsPrimary'] { background:@accent@; color:@accent_text@; border-color:@accent@; }
QWidget[settingsSurface='true'] QPushButton[role='settingsPrimary']:hover { background:@accent_hover@; }
QWidget[settingsSurface='true'] QPushButton[role='settingsPrimary']:pressed { background:@accent@; }
QWidget[settingsSurface='true'] QPushButton[role='settingsPrimary']:focus { border-color:@text@; }
QWidget[settingsSurface='true'] QPushButton[role='settingsIcon'] { padding:4px; background:@elevated@; }
QWidget[settingsSurface='true'] QPushButton[role='settingsIcon']:hover { border-color:@accent@; }
QWidget[settingsSurface='true'] QPushButton[role='settingsIcon'][previewState='playing'] {
    background:@success@; border-color:@success@; color:@success_text@; }
QProgressBar#voicePreviewLoading { background:@elevated@; border:0; border-radius:3px; }
QProgressBar#voicePreviewLoading::chunk { background:@accent@; border-radius:3px; }
QWidget[settingsSurface='true'] QToolButton[role='voiceEdit']:disabled { background:@surface@; border-color:@border@; }
QWidget[settingsSurface='true'] QPushButton:disabled,
QWidget[settingsSurface='true'] QPushButton[role='settingsPrimary']:disabled,
QWidget[settingsSurface='true'] QPushButton[role='settingsIcon']:disabled,
QWidget[settingsSurface='true'] QLineEdit:disabled,
QWidget[settingsSurface='true'] QPlainTextEdit:disabled,
QWidget[settingsSurface='true'] QComboBox:disabled { background:@surface@; color:@muted@; border-color:@border@; }
QWidget[settingsSurface='true'] QCheckBox::indicator { width:14px; height:14px; border-radius:4px; background:@background@; }
QWidget[settingsSurface='true'] QCheckBox::indicator:checked { background:@accent_text@; border:4px solid @accent@;
                                                              width:8px; height:8px; }
QWidget[settingsSurface='true'] QCheckBox::indicator:hover,
QWidget[settingsSurface='true'] QCheckBox::indicator:focus { border-color:@accent_hover@; }
QWidget[settingsSurface='true'] QCheckBox:disabled { color:@muted@; }
QWidget[settingsSurface='true'] QCheckBox::indicator:disabled { background:@surface@; border-color:@border@; }
QWidget[settingsSurface='true'] QCheckBox::indicator:checked:disabled { background:@background@; border-color:@muted@; }
QDialog#diagnosticExportOptions QRadioButton::indicator {
    width:12px; height:12px; border:1px solid @muted@; border-radius:7px; background:@background@; }
QDialog#diagnosticExportOptions QRadioButton::indicator:checked {
    width:6px; height:6px; border:4px solid @accent@; border-radius:7px; background:@accent_text@; }
QDialog#diagnosticExportOptions QRadioButton::indicator:hover,
QDialog#diagnosticExportOptions QRadioButton::indicator:focus { border-color:@accent_hover@; }
QWidget[settingsSurface='true'] QSlider::groove:horizontal { height:4px; border-radius:2px; background:@border@; }
QWidget[settingsSurface='true'] QSlider::sub-page:horizontal { background:@accent@; border-radius:2px; }
QWidget[settingsSurface='true'] QSlider::handle:horizontal { width:14px; margin:-6px 0;
                                                            border:1px solid @accent@; border-radius:8px; background:@accent@; }
QWidget[settingsSurface='true'] QSlider::handle:horizontal:hover,
QWidget[settingsSurface='true'] QSlider::handle:horizontal:focus { background:@accent_hover@; border-color:@text@; }
QWidget[settingsSurface='true'] QSlider::handle:horizontal:disabled,
QWidget[settingsSurface='true'] QSlider::sub-page:horizontal:disabled { background:@border@; border-color:@muted@; }
QWidget[settingsSurface='true'] QGroupBox { font-weight:600; border:1px solid @border@;
                                           border-radius:8px; margin-top:9px; padding-top:6px; }
QWidget[settingsSurface='true'] QGroupBox::title { subcontrol-origin:margin; left:8px; padding:0 4px; }
QWidget[settingsSurface='true'] QTreeWidget, QWidget[settingsSurface='true'] QListWidget {
    background:@background@; border:1px solid @border@; border-radius:7px;
    selection-background-color:@elevated@; selection-color:@text@; }
QWidget[settingsSurface='true'] QListWidget#settingsNavigation,
QWidget[settingsSurface='true'] QListWidget#settingsNavigation:focus {
    border:0; background:@background@; outline:0; }
QListWidget#settingsNavigation::item { padding:7px 8px; border-radius:8px; color:@muted@; }
QListWidget#settingsNavigation::item:hover:!selected { background:@surface@; color:@text@; }
QListWidget#settingsNavigation::item:selected { background:@accent@; color:@accent_text@; }
QDialog[settingsSurface='true'], QInputDialog { background:@background@; }
QToolTip { padding:4px 7px; }
"""
TOKENS = dict(LIGHT_TOKENS)


def settings_layout(layout, margins=(16, 12, 16, 14), spacing=8):
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def settings_surface(widget, layout=None):
    widget.setProperty('settingsSurface', True)
    if layout is not None:
        settings_layout(layout)


def settings_card_heading(frame, layout, title):
    from PySide6.QtWidgets import QLabel

    frame.setProperty('role', 'card')
    settings_layout(layout)
    heading = QLabel(title)
    heading.setProperty('role', 'section')
    layout.addWidget(heading)


def settings_primary(button):
    button.setProperty('role', 'settingsPrimary')
    return button


def stylesheet(name='light'):
    tokens=DARK_TOKENS if name=='dark' else LIGHT_TOKENS
    result=TEMPLATE
    for key,value in tokens.items():result=result.replace('@'+key+'@',value)
    return result


STYLE=stylesheet()


def apply_theme(app,name):
    from PySide6.QtGui import QPalette,QColor
    tokens=DARK_TOKENS if name=='dark' else LIGHT_TOKENS
    TOKENS.clear();TOKENS.update(tokens)
    sheet=stylesheet(name)
    if app.styleSheet()==sheet:
        return  # New windows inherit it; do not repolish every existing dialog.
    palette=QPalette()
    for role,key in ((QPalette.ColorRole.Window,'background'),(QPalette.ColorRole.WindowText,'text'),
        (QPalette.ColorRole.Base,'surface'),(QPalette.ColorRole.AlternateBase,'elevated'),
        (QPalette.ColorRole.Text,'text'),(QPalette.ColorRole.Button,'button'),
        (QPalette.ColorRole.ButtonText,'text'),(QPalette.ColorRole.Highlight,'accent'),
        (QPalette.ColorRole.HighlightedText,'accent_text'),(QPalette.ColorRole.PlaceholderText,'muted'),
        (QPalette.ColorRole.ToolTipBase,'surface'),(QPalette.ColorRole.ToolTipText,'text')):
        palette.setColor(role,QColor(tokens[key]))
    app.setPalette(palette);app.setStyleSheet(sheet)
