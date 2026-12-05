"""Show a concise modal About dialog with the application's basic workflow.

``MainWindow`` opens this dialog; the separate ? button opens the installed
PDF manual. The dialog uses PySide6 widgets and does not read or modify project
data or run an optimizer.
"""

from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout


class HelpDialog(QDialog):
    """Brief information about the application."""
    
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Copyright EPANET-OPL v0.1.0")
        self.resize(300, 150)
        self.setModal(True)
        
        layout = QVBoxLayout(self)
        
        title = QLabel("<b>EPANET-OPL</b>")
        title.setStyleSheet("font-size: 14px;")
        
        message = QLabel(
            "Copyright © 2026 Soumitra Ganguly.\n\n"
            "All rights reserved.\n"
                      
        )
        message.setWordWrap(True)
        
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        close_btn.setMaximumWidth(100)
        
        layout.addWidget(title)
        layout.addWidget(message)
        layout.addStretch()
        layout.addWidget(close_btn)
