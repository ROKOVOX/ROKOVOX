"""Read-only cue presentation. No admission, synthesis or playback decisions."""
import math
from PySide6.QtCore import Qt,QEvent
from PySide6.QtGui import QTextDocument,QTextOption
from PySide6.QtWidgets import QFrame,QLabel,QPlainTextEdit,QVBoxLayout,QSizePolicy,QLayout


class CueText(QPlainTextEdit):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setReadOnly(True);self.setFrameShape(QFrame.Shape.NoFrame)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        option=self.document().defaultTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDefaultTextOption(option)
        self.document().setDocumentMargin(0)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setStyleSheet('QPlainTextEdit { background: transparent; border: none; padding: 0; font-size:20px; }')
        self.setAccessibleName('Текст последней реплики')
        self.textChanged.connect(self.fit_content)

    def fit_content(self):
        # QPlainTextDocumentLayout reports height in lines. Measure a document
        # with the same font, wrapping, margins and actual viewport width in px.
        doc=QTextDocument();doc.setDefaultFont(self.font())
        doc.setDefaultTextOption(self.document().defaultTextOption())
        doc.setDocumentMargin(self.document().documentMargin())
        doc.setPlainText(self.toPlainText());doc.setTextWidth(max(1,self.viewport().width()))
        extra=self.height()-self.viewport().height()
        line=self.fontMetrics().lineSpacing();margin=2*self.document().documentMargin()
        # Plain-text viewport needs a small cursor/rounding allowance beyond
        # QTextDocument's fractional line bounds, including the last descender.
        height=math.ceil(min(max(doc.size().height(),line+margin),6*line+margin)+extra+4)
        if self.height()!=height:self.setFixedHeight(height)

    def resizeEvent(self,event):
        super().resizeEvent(event);self.fit_content()

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange,QEvent.Type.StyleChange):self.fit_content()

    def show_text(self,text):
        self.setPlainText(text);self.fit_content();self.verticalScrollBar().setValue(0)


class SpeakerName(QLabel):
    def fit_content(self):
        height=self.heightForWidth(max(1,self.width()))
        if height>0 and height!=self.height():self.setFixedHeight(height)

    def setText(self,text):
        super().setText(text);self.fit_content()

    def resizeEvent(self,event):
        super().resizeEvent(event);self.fit_content()

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange,QEvent.Type.StyleChange):self.fit_content()


class LastCueCard(QFrame):
    def __init__(self,parent=None):
        super().__init__(parent);self.setProperty('role','card')
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Maximum)
        layout=QVBoxLayout(self);layout.setContentsMargins(12,8,12,8);layout.setSpacing(4)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.heading=QLabel('ПОСЛЕДНЯЯ РЕПЛИКА');self.heading.setProperty('role','eyebrow')
        self.speaker=SpeakerName();self.speaker.setTextFormat(Qt.TextFormat.PlainText)
        self.speaker.setWordWrap(True);self.speaker.setMinimumWidth(0)
        self.speaker.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.speaker.setStyleSheet('font-size:15px; font-weight:600;')
        self.text=CueText()
        layout.addWidget(self.heading);layout.addWidget(self.speaker);layout.addWidget(self.text)
        self.clear_cue()

    def clear_cue(self, message='Ожидание субтитров…'):
        self.speaker.clear();self.speaker.hide();self.text.show_text(message)

    def show_cue(self,speaker,text):
        self.speaker.setText(speaker);self.speaker.show();self.text.show_text(text)
